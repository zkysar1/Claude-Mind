# Pipeline JSONL Format

Hypothesis pipeline records use JSONL (one JSON object per line) with script-based access:

## File Layout
- `world/pipeline.jsonl` — Live records (discovered, active, resolved)
- `world/pipeline-archive.jsonl` — Archived records (append-only)
- `world/pipeline-meta.json` — Metadata (stage_counts, accuracy cache, micro_hypothesis_stats)

## Record Schema
Required: `id`, `title`, `stage`, `horizon`, `type`, `confidence`, `position`, `formed_date`, `category`
Defaults: `slug` (from id), `rationale` (""), `outcome` (null), `reflected` (false), `surprise` (null)
Optional: `outcome_detail`, `outcome_date`, `reflected_date`, `reflected_by`, `verification`, `resolves_by`,
          `resolves_no_earlier_than`, `strategy`, `depth`, `mechanism`, `context_manifest`,
          `context_quality`, `process_score`, `replay_metadata`, `source_validation`, `experience_ref`,
          `evidence_for`, `evidence_override`, `tests_node`, `node_verdict` (both: § Tested-Node Link below)

ID format: `YYYY-MM-DD_slug` (regex: `^\d{4}-\d{2}-\d{2}_[a-z0-9-]+$`)

Writer-stamped, do not supply, ENFORCED: `resolved_at`, `resolved_by`.
`_stamp_resolution_provenance` (`mind_api/src/world/pipeline_write.py`)
sets them once at resolution and never overwrites them, but ONLY on a move INTO
`resolved` (`move`) or an add at stage `resolved` (`add`). A record that
reaches `archived` without passing through `resolved` is never stamped (see
Coverage below).

The "do not supply" is enforced, not just documented (g-115-10788, 2026-10-13).
The pre-fix posture had a hole on every write path: the stamp fills only
ABSENT values and runs AFTER the caller merge applies every supplied key
(`_refusal_for_writer_stamped_fields`, `:626`, records the first-person
instance — g-001-02 occ45 stored a hand-built `05:55:00` against a write at
`~05:38` and had to be corrected afterwards). Now:

- **move INTO `resolved`** carrying a caller `resolved_at` / `resolved_by` in
  the merge → `400 writer_stamped_field_forbidden`, nothing written. Back-date
  in `outcome_date` instead (the caller's date-only field) — the writer stamps
  the full-second clock itself.
- **add at `stage=resolved`** carrying either field → same 400, nothing written.
- **update (whole record)** re-supplying either field → same 400 (the
  replacement overwrites the writer's stamp — the third hole).
- **update-field** refuses a `resolved_at` / `resolved_by` write without
  `--override-reason '<why>'`; with a reason the write lands and the reason is
  appended to the record's `outcome_detail`
  (`[override_reason g-115-10788: ...]`), so a later reader can see the value
  was not writer-stamped. That is the audit trail for correcting a genuinely
  wrong stored clock (the occ45 case); it is the ONLY path that may rewrite the
  clock, and the reason is what makes it auditable. Every other field is
  unaffected — `outcome_date` stays caller-writable (the window math above
  depends on callers supplying it).

The refusal fires BEFORE the record lock on move/add (the merge loop never
runs) and before the stage guard on update-field, so a forged clock and a
forged stage transition are separate refusals. The digest windows in the next
section count resolutions on `resolved_at` (g-115-10706), which is why a
caller-forged clock on that field matters.

## Resolution Timestamps: Key Windows on `resolved_at`

A resolved record carries TWO resolution dates, and they are not interchangeable:
- `outcome_date` is DATE-ONLY and CALLER-supplied, in the resolve merge JSON.
- `resolved_at` is stamped by the WRITER, to the second.

Count resolutions inside a window [since, now) on `resolved_at`. Fall back to `outcome_date` only
when `resolved_at` is absent, and report the records carrying NEITHER field beside the count
(guard-6828@ayoai-mind). The fallback is itself a date-only key: a record whose `outcome_date` is `since`'s
own date cannot be placed. Report it as UNPLACEABLE beside the count; never include it (date floor)
or exclude it (midnight parse) silently.

A date key at a mid-day boundary errs in a direction set by how it is compared:
- a date floor RE-COUNTS the part of the boundary day before `since`;
- a midnight parse DROPS the part after it.

Measured 2026-09-23 (g-001-04, window since 2026-09-22T11:16:58):
- a date floor gave 5 CONFIRMED / 5 CORRECTED;
- `resolved_at` gave 3 / 1, which is exactly the `--accuracy` numerator's delta over the same
  interval (rb-11681@ayoai-mind).

Coverage: `resolved_at` is present on 167 of 168 scoreable records with `outcome_date` >=
2026-09-01. The one without it carries `resolved_by` but no `resolved_at`, so it was resolved on a
path that did not run the stamp. It falls on the measured window's boundary day: a date-floor
fallback would have counted it and printed 4 CONFIRMED against the +3 delta. The digest builder
(`completion_digest.py`) applies this rule as of g-115-10706 and prints the UNPLACEABLE count beside
its Learning line. The rule's one copy is `core/scripts/_hyp_window.py`, which the digest and the
`pipeline-read.sh --resolved-since` selector both import (2026-12-18). With a window, the
digest reads that selector, so its population is the live and archived stores together; the
live-only `--stage resolved` read is its fallback and its lifetime read.

Non-scoreable outcomes are a different population, and a `resolved_at` window drops most of them.
Re-measured 2026-09-24 (zeta, g-001-04; same `outcome_date >= 2026-09-01` scope, resolved and
archived stages): scoreable 184 of 185 (the same one record); EXPIRED 1 of 54; UNRESOLVABLE 35 of 72.
- EXPIRED lacks the stamp BY DESIGN. The `archive_sweep` expiry branch (`pipeline_write.py`)
  writes it straight to `archived` as a non-resolution and calls no stamp. Window EXPIRED on
  `outcome_date`, which that branch sets to the sweep date.
- UNRESOLVABLE splits by route: a move through `resolved` is stamped, one straight to `archived` is
  not. This is inferred from the stamp's `target_stage == "resolved"` condition and was not traced
  record by record.
- 55 records carry `resolved_by` WITHOUT `resolved_at` (30 EXPIRED, 25 UNRESOLVABLE), and 35 carry
  neither. No stamp path writes `resolved_by` alone, so where those values came from is not established.

## Formation-Quality Gate (move to a non-discovered stage)

`pipeline-add.sh` accepts a skeletal record (only the base Required fields
above), but `pipeline-move.sh` INTO a non-discovered stage (`active` /
`resolved`) enforces `validate_formation_quality` (g-240-36), which is
STRICTER than the add-time schema. Populate these BEFORE the move or it is
rejected with `formation_quality_failed`:

- **`claim` >=20 chars** — required for ANY non-discovered stage; the testable
  assertion. (Discovered stage is exempt when `claim` is absent or blank. There
  is NO fallback to `title`: both validators read `claim` alone, so a record whose
  prediction sits only in `title`/`position` is refused at the move until `claim`
  is filled (g-115-3909). A non-blank `claim` under 20 chars is rejected even at
  discovered.)
- **`resolves_by` + a resolution method** — short/long-horizon records must name
  a resolution date (`resolves_by`) AND >=10 chars in one of
  `resolution_criteria` / `resolution_method` / `rationale` (HOW the outcome gets
  decided). Micro/session horizons are exempt (implicit self-check).
- **`measurement_channel` >=5 chars** — short-horizon `active` records must name
  the artifact/log/script/metric that settles the prediction (or
  `verification_channel` / `resolution_source`). Long-horizon exempt (external
  events); discovered exempt (still drafting).

Include these in the INITIAL `pipeline-add.sh` payload to avoid the
add-clean-then-move-rejected round-trip. Source of truth:
`core/scripts/pipeline.py::validate_formation_quality`. (rb-2609@ayoai-mind)

## Script-Based Access (Exclusive Data Layer)
The LLM NEVER reads or edits pipeline JSONL files directly. All operations go through scripts:

| Script | Purpose | Stdin |
|--------|---------|-------|
| `pipeline-read.sh --stage <s>` | All records in stage | — |
| `pipeline-read.sh --id <id>` | Single record (live then archive) | — |
| `pipeline-read.sh --summary` | Compact one-liner per record | — |
| `pipeline-read.sh --counts` | Stage counts from meta | — |
| `pipeline-read.sh --accuracy` | Accuracy report from meta | — |
| `pipeline-read.sh --unreflected` | Stage resolved OR archived + reflected=false (live wins over archive; widened by g-115-5358). NOT the reflectable set: filter outcome in {CONFIRMED, CORRECTED} before acting | — |
| `pipeline-read.sh --replay-candidates` | Spaced repetition filter | — |
| `pipeline-read.sh --resolved-since <ISO>` | Hypotheses resolved inside a window over the live+archive union (live wins), placed by the rule above: compact rows plus counts, the UNPLACEABLE ones counted apart. Records without an outcome are skipped and counted | — |
| `pipeline-read.sh --archive` | Archived records | — |
| `pipeline-read.sh --meta` | Full metadata | — |
| `pipeline-dashboard.sh` | /boot's numbers as one JSON line: stage counts and oldest, active rows, resolving within 48h, stale discovered, accuracy (overall, last 5/10, week, month, by category) and calibration, windows keyed on `resolved_at` | — |
| `pipeline-add.sh` | Validate + append (default stage=discovered) | JSON |
| `pipeline-update.sh <id>` | Validate + replace record | JSON |
| `pipeline-update-field.sh <id> <field> <value>` | Update single field | — |
| `pipeline-move.sh <id> <stage>` | Move between stages (optional stdin JSON merge) | JSON |
| `pipeline-archive.sh` | Sweep old resolved to archive | — |
| `pipeline-recompute-meta.sh` | Full recount from records | — |
| `pipeline-meta-update.sh <field> <value>` | Update single meta field | — |

Key design: `pipeline-move.sh` with stdin merge enables atomic resolve operations:
```bash
echo '{"outcome":"CONFIRMED","surprise":2,"outcome_date":"2026-03-09"}' | pipeline-move.sh <id> resolved
```

Scripts validate JSON schema before writing. On validation failure: exit non-zero with error.
The daemon serves them: `mind_api/src/world/pipeline.py` (reads) and `pipeline_write.py` (writes).
`pipeline-dashboard.sh` runs `core/scripts/pipeline-dashboard.py`.

## Tombstone-in-Live Archival (g-115-1986 / g-115-2326)

A move to `archived` does NOT remove the record from `pipeline.jsonl` — it
stays as a `stage=archived` tombstone carrying an `archived_date` (its prune
clock), and the archive copy is appended to `pipeline-archive.jsonl` exactly
once (deduped by id). Rationale: the own-cloud merge is a per-file
union-by-id that cannot express a cross-file removal, so a pre-removal
remote copy used to resurrect archived records at their old stage (94
records, 2026-07-11); the in-place stage flip converges fleet-wide via the
monotonic stage rank. `archive_sweep` maintains tombstones: stamps a missing
`archived_date`, prunes tombstones older than `PRUNE_GRACE_DAYS` (14d,
`pipeline_write.py`), and reports `pruned_count` alongside `archived_count`.
Consequences for readers: `stage=archived` records in the LIVE file are
normal (not corruption); an id may exist in BOTH files by design —
`compute_meta` (CLI + daemon) dedups the join by id so nothing double-counts.

## A member's forget and undo, and the merge (g-335-1726 u7a)

A member's soft forget of a hypothesis (`knowledge-edit-apply.py`) stamps `forgotten_at` and
blanks the statement (`claim`, `title`). Its undo stamps `restored_at` FIRST, puts the statement
back, and clears `forgotten_at` LAST (the key stays, set to null). Exposure reads `forgotten_at`
alone (`knowledge_projection.is_forgotten`); `restored_at` never decides what is shown. Both stamps
are whole-second UTC and each is pushed past the stamps the record already carries
(`knowledge_retention.strictly_after`), so two events in one second, or a box whose clock runs
behind, still order forget < undo < forget.

`coordination_merge._merge_pipeline_record` takes the statement and both stamps as ONE group, whole,
from the copy whose event is later (`_forget_event`: the later stamp, then hidden over shown, then a
finished undo over one that has not cleared the marker, then the group's content). A record nobody
forgot merges exactly as before. So a stale copy at a higher stage cannot bring a forgotten
statement back, a stale copy of a forget cannot undo an undo, and a merge only ever produces a
state a writer passed through. Residue: two copies of ONE event caught at different writes (marker
stamped, text not yet blanked) are ordered by content, so the unblanked one can stand; the erase
sweep (`knowledge_erase.py`, g-335-1726 u4) owns re-blanking a marked record whose window has closed
and whose text is not the tombstone, and with it the record's supporting prose (a field is blanked when
its VALUE is text, decided by shape and not by a list of names: the statement fields are the one
exception that is blanked by name, and the identity names are never blanked). The supporting prose is
NOT in the merge's forget group, so a stale copy from another box can bring it back: a hardening unit,
not part of u4.
Why the sweep is what it is, and what it leaves open: `core/config/rationale/knowledge-erase-sweep.md`.

## The outcome enum — and why there is no REFUTED (g-115-399, 2026-09-05)

`VALID_OUTCOMES = {"CONFIRMED", "CORRECTED", "EXPIRED", "UNRESOLVABLE"}`
(`core/scripts/pipeline.py`). **There is no `REFUTED`, and no lowercase
form** — either is rejected `validation_failed` at the writer.

A prediction that was simply WRONG therefore has no dedicated value. Record it
as **`CORRECTED`** and state the mapping in `outcome_detail` ("REFUTED on the
stated criteria; maps to CORRECTED here"), so a later reader is not left
inferring which sense was meant.

**Consequence for anyone ANALYSING this store — this is the load-bearing half.**
`CORRECTED` is an OVERLOADED bucket. It holds both "prediction wrong, and here
is the replacement model" and "prediction disconfirmed, nothing replaced". Any
analysis that reads `CORRECTED` as *"a correction was learned"* over-counts, and
the two senses are not separable by any field — only by reading
`outcome_detail`. Measured 2026-09-05 (zeta, union of `resolved` +
`archived` = 1,644 records): **52 records (3.2%) carry a hand-written REFUTED
note**, 30 of them filed `CORRECTED`, written by **all five agents** (alpha 12,
zeta 10, echo 6, bravo 6, foxtrot 2, +16 unattributed), spanning to that same
day — five agents independently rediscovering one enum gap because the
convention they were told to load did not state it.

A second consequence, for anyone filtering on `surprise`: **`surprise >= 4` is a
NO-OP on `CORRECTED`.** Surprise is DERIVED, not caller-supplied
(`_surprise.apply_derived_surprise`, g-115-3801), and no CORRECTED record scores
below 4 — measured same run, 98 of 98 in-window CORRECTED records passed it. The
discriminating cut is `>= 7` (6 of those 98). A `surprise >= 4` filter over
CORRECTED selects the whole population while reading like a quality bar.

Related: `guard-5065@ayoai-mind` (check the token is in `VALID_OUTCOMES` BEFORE
pre-registering a resolution criterion that names one) and `guard-5709@ayoai-mind`
(uppercase only). `guard-5065@ayoai-mind` already existed through every one of the 52
rediscoveries — the gap was never the missing rule, it was that this file, which
callers are explicitly told to load rather than guess from, omitted the fact
(`guard-1984@ayoai-mind`: a guardrail cannot outvote the instrument it guards).

Adding `REFUTED` to the enum is deliberately NOT done here: `guard-334@ayoai-mind` requires
identifying every consumer of `VALID_OUTCOMES` first (accuracy stats, calibration
bands, `/reflect` reflectable-outcome sets, dashboards), which is a separate
change with its own migration for the 30 existing CORRECTED-as-REFUTED records.

## Resolution-Evidence Requirement (g-303-27)

A move INTO the `resolved` stage with `outcome` of `CONFIRMED` or `CORRECTED`
is REJECTED (`400 resolution_evidence_required`) unless the record carries at
least one verifiable external-evidence pointer, so the accuracy number is
independently auditable (from the g-303-15 calibration-honesty audit: ~53% of
CONFIRMED/CORRECTED records had no `outcome_detail` at all). Enforced at the
resolution single-writer (the daemon `pipeline_write.move` -> resolved, plus
`add` at `stage=resolved`); `update`/`update-field` are tweak paths and stay
ungated so legacy evidence-less records can still be edited.

An evidence pointer is any of: a structured `experience_ref` / `evidence_for`
field, OR a recognized shape in `outcome_detail` / `rationale` / `verification`
/ `links` — a goal-id (`g-NNN-NN`), commit SHA, `file:line`, session-id, an
`rb-`/`guard-`/`exp-`/`msg-` id, a canonical-script name (`foo.sh`/`foo.py`),
or a percentage with measurement context. The detector is GENEROUS (any one
shape passes); the precise compliance rate is tracked separately as
`accuracy.evidence_pct` in `pipeline-meta.json` (surfaced via
`pipeline-read.sh --accuracy`).

`EXPIRED` / `UNRESOLVABLE` outcomes are exempt (no prediction was validated).
Escape hatch: set `evidence_override` to a short non-empty reason string in the
resolve merge JSON (e.g. a math proof where the derivation IS the evidence).
The reason persists in the record (more auditable than a transient CLI flag).

## Tested-Node Link (`tests_node`) and Its Calibration Row (g-306-553)

`tests_node` links a hypothesis to the knowledge-tree node whose CLAIM it tests.
Write it at FORMATION, in the `pipeline-add.sh` payload:

```json
"tests_node": {"key": "<the node's key in _tree.yaml>", "stance": "supports"}
```

- `key`: the node's index key. Confirm it resolves with `tree-read.sh --node <key>`.
- `stance`: `supports` when the prediction IS the node's claim, so it comes true
  only if the claim holds; `challenges` when the prediction is that the claim fails.

Set it only when the prediction tests something the node itself asserts, and link
one node. A node you merely read belongs in `context_consulted`; linking it scores
the node on a claim it never made.

At RESOLUTION, add `node_verdict` to the resolve merge JSON: `survived`, `refuted`,
`revised` or `unknown`. It judges the NODE's claim, not the prediction. Give it on
every CORRECTED: a bare CORRECTED is never mapped, because a prediction can miss
its criterion while the node's mechanism held (guard-2728@ayoai-mind), so without it the row
is recorded as `unknown`. On CONFIRMED it may be omitted: `supports` maps to
`survived` and `challenges` to `refuted`, on an exact outcome match (guard-654@ayoai-mind).

What it produces: once the daemon has written a move INTO `resolved` (or an add at
stage `resolved`), `pipeline-move.sh` / `pipeline-add.sh` append one row to
`world/confidence-calibration-ledger.jsonl`. The row carries the node's
`declared_confidence` read from the `_tree.yaml` INDEX at that moment, `evidence_ref`
set to the hypothesis id, and `source: hypothesis-resolution`. EXPIRED and
UNRESOLVABLE outcomes write nothing, and a later verdict correction through
`pipeline-update-field.sh` writes no new row. Mapping and placement:
`core/config/conventions/confidence-calibration-ledger.md`.
