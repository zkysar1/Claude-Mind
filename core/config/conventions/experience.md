# Experience Archive JSONL Format

Experience records store full-fidelity interaction traces in JSONL with script-based access.

## File Layout
- `agents/<agent>/experience.jsonl` — Live experience records
- `agents/<agent>/experience-archive.jsonl` — Archived experiences (append-only)
- `agents/<agent>/experience-meta.json` — Metadata (totals, by_type, by_category)
- `agents/<agent>/experience/{id}.md` — Full content files (one per experience)

## Record Schema
**Caller MUST supply** (`REQUIRED_FIELDS`, `experience.py`): `id`, `type`,
`category`, `summary`, `content_path`. Omitting any returns
`{"error":"validation_failed","detail":"Missing required fields: {...}"}`.

**Script-owned — caller MUST NOT supply**: `created`. It is stamped at add time
from the system clock (`_stamp_now`, `experience_write.py`); any stdin value is
overwritten, and `update-field` rejects `field == "created"`. (This line
previously listed `created` under "Required", which told callers to supply a
field they must not supply — corrected 2026-07-21, g-115-2847.)

`content_path` must point to a file that EXISTS ON DISK at add time
(`validate_record`, `experience.py`) — write the `.md` before calling the script.

Optional `spark_answers`: `{"asked": [question ids], "fired": [question ids]}`, set by the spark step after its increment call, so each productive goal's spark answers are one labelled row. A record without it means not recorded, never that nothing fired: in-place field edits on this store have been lost to peer sync (g-115-7072).

Default: `goal_id` (null), `hypothesis_id` (null), `tree_nodes_related` ([]), `verbatim_anchors` ([]), `retrieval_stats` (zeros), `archived` (false), `archived_date` (null)
Set only by `experience-retire.sh`: `retired_reason` (the caller's reason; see "Retiring a Record")

ID format: `exp-{source-id-or-slug}` (regex: `^exp-[a-z0-9._-]+$`)
Valid types: `goal_execution`, `hypothesis_formation`, `research`, `reflection`, `user_correction`, `user_interaction`, `execution_reflection`, `chat_session`

> **Validation failures are easy to miss.** The error object is valid JSON, so a
> caller reading `.id` off the response gets `None` and can report success while
> nothing was written. Confirm with
> `grep -c "<experience_id>" agents/<agent>/experience.jsonl` → `1`.

Element schemas (enforced by `experience-add.sh` validation):
- `verbatim_anchors` — list of `{key, content}` objects, NOT plain strings.
  `key` is a short slug; `content` is the verbatim excerpt. A list of bare
  strings is rejected with `Each verbatim_anchor must have 'key' and 'content' fields`.
- `tree_nodes_related` — list of node-key strings.
- `created` is SCRIPT-OWNED (stamped at add time); do NOT supply it on stdin.

## Script-Based Access (Exclusive Data Layer)
The LLM NEVER reads or edits experience JSONL files directly. All operations go through scripts:

| Script | Purpose | Stdin |
|--------|---------|-------|
| `experience-read.sh --id <id>` | Single record (live then archive) | — |
| `experience-read.sh --category <cat>` | Records by category (live only) | — |
| `experience-read.sh --goal <goal-id>` | Records by goal | — |
| `experience-read.sh --hypothesis <hyp-id>` | Records by hypothesis | — |
| `experience-read.sh --summary` | Compact one-liner per record | — |
| `experience-read.sh --type <type>` | Records by type | — |
| `experience-read.sh --most-retrieved [N]` | Top N by retrieval_count | — |
| `experience-read.sh --least-retrieved [N]` | Bottom N by retrieval_count | — |
| `experience-read.sh --archive` | Archived records | — |
| `experience-read.sh --meta` | Metadata | — |
| `experience-add.sh` | Validate + append record | JSON |
| `experience-update-field.sh <id> <field> <value>` | Update one top-level field. A dotted name is refused (`dotted_field_rejected`); to change part of a list or object, pass the whole new value with `--value-file` | — |
| `experience-update-fields.sh <id> '<json object>'` | Set SEVERAL flat fields in ONE write and validate the whole record once, after all of them. The repair for a record missing two required fields (`category` AND `content_path`), which one field at a time can never fix. Same `created` and dotted-name refusals; `--value-file` for a long object | — |
| `experience-retire.sh <id> '<reason>'` | Take ONE live record out of retrieval service WITHOUT validating it (see "Retiring a Record"). `--value-file` for a long reason | — |
| `experience-archive.sh` | Sweep old/low-utility to archive | — |
| `experience-meta-update.sh <field> <value>` | Update metadata | — |

Scripts validate JSON schema before writing. On validation failure: exit non-zero with error.

**Live/archive intersection check (g-378-17551).** The list readers read the live file only and `--archive` takes no other flag, so the check "no id is in both stores" is two plain reads and a set operation on their ids, never a raw store read: `experience-read.sh --recent 100000` (the live ids; `--recent` cuts nothing below its N) and `experience-read.sh --archive` (the archive ids), then intersect. Control it each time: row count equals distinct-id count in each list, the live list equals the union of the `--type` reads, and one archive id planted into the live set must show as 1. Measured 2026-12-13 on one agent: 1125 live rows, 966 archive rows, intersection 0; `--meta` read `total_live` 1139 on the same day, 14 above the 1125 rows both live readers returned, so take the live count from the reader, not from `--meta`. `--goal <id> --archive` runs goal mode on the live store (guard-5903@ayoai-mind).
The daemon serves them: `mind_api/src/endpoints/experience.py` (reads) and `experience_write.py` (writes).

## Retiring a Record (g-115-11646)

`experience-update-field.sh` and `experience-update-fields.sh` validate the WHOLE record after the write, so a record that lacks a required field is refused for the field still missing, every time. The pre-fix session-end hook wrote such records: no `category`, no `content_path`, `created_at` in place of `created`. `experience-retire.sh` is the route that does not run through that validator.

- **What it writes.** `archived: true`, `archived_date` (today) and `retired_reason` on the one record, and nothing else: no normalize, no backfill, no repair. The reason is required, because it is the only record of why.
- **What stops.** `retrieve.sh` skips an `archived` record, so retrieval stops returning it at once. The next `experience-archive.sh` sweep moves it to `experience-archive.jsonl` whatever `created` it carries: the sweep's already-archived clause runs before the `created` parse that skips a record without one.
- **What does not stop yet.** The list reads (`experience-read.sh --category / --goal / --type / --recent`) keep showing it from the live file until that sweep; `--id` finds it live or archived. A reader of the ARCHIVE added later (g-115-6084 widens retrieval to it) must skip a record that carries `retired_reason`, or the retire is undone there.
- **Idempotent.** A record already flagged, or already in the archive, answers `already_archived` and is left as it was, so the first reason is kept. An unknown id exits 1.

## Registering a Relayed Record (g-115-11292, g-399-08)

A Body that does not hold an agent's live runner claim cannot append to that agent's
`experience.jsonl` (`no_claim`: the write fence refuses it). The add endpoint then relays the record:
it writes the row and the `.md` text to `world/experience-relay/<agent>/<id>.<sha8>.json`, pushes that
file to the store and says so in its reply (`RELAYED`, or `NOT RELAYED` and why). The claim holder's
daemon registers relayed items in its background pull cycle (`experience_relay.intake`): it writes the
`.md`, appends the row (`reconciled_by: experience-relay`), skips an id already in either index, never
overwrites a different `.md` and never deletes an item.

**What the writing Body does.** Nothing more: no retry, no relay goal, no add from another box. `NOT
RELAYED YET` (the push failed) needs nothing either, as the sync sweep sends the item; only a
`NOT RELAYED` that names an error asks for the add on the holder's box.
`/respond` archives only an interaction that created an artifact: one that only strengthened existing
artifacts is routine and gets no record. Read the row back later with `experience-read.sh --id <id>`.

### Files that arrive through git (`experience-reconcile.py --post-merge`)

Agents' `experience/` dirs are ignored by git (g-399-08), so this lane serves only a checkout that
still tracks them: it registers an `.md` a merge adds. The front matter must carry `type` and
`category`: the lane builds the row from them, examines an arrival once, and defers for good a file
whose category it cannot recover (gate 3). Without a `category` line the lane takes the category of the
goal a `goal_id:` line names, when it finds that goal in a queue; add that line too when the record
served a goal. `experience-record.sh`, the writer `/respond` 6.1f and 7.5c, `/research-topic` and
`/encode-session` 1.5 call, writes `type`, `category` and any `goal_id` into the front matter for this
reason, exits 4 on `no_claim` with the `.md` kept, and
`core/scripts/tests/test_experience_reconcile_respond_template.py` runs 7.5c's call through the lane.
`/stop` step 1.5 b writes the two lines itself, in one shell call; `test_stop_save_flag.py` runs that
call through the lane.

**Trigger.** `iteration-push.sh` runs `experience-reconcile.py --post-merge --apply --repo <repo>
--watermark <GITDIR>/iteration-push-experience-reconcile-watermark` right after the store-regression
scan, on every call that is neither `--dry-run` nor a cron tick: after the integrate, and on the exits
where the integrate deferred or conflicted (the step reads `watermark..HEAD` and needs nothing from the
merge). Fail-open: a script that cannot run is logged (`experience-reconcile: could not run (rc=N)`)
and never blocks the integrate or the push.

**What it examines.** Only the `exp-*.md` files git ADDED under an agent's `experience/` dir between
the watermark commit and `HEAD`; it never lists the directory. The legacy backlog is therefore out of
its reach (measured by dry-run, 2026-10-31, five agents: 336/164, 135/65, 54/10, 137/68, 113/55
orphan/recoverable `.md`), and registering it would re-stamp `created` to now on months-old traces. That
stays a manual `experience-reconcile.py [--apply]` sweep.

**Gates (all in the script; the shell wrapper adds none).**
1. Not a worker Body: its fork `working-memory.yaml` exists, so the script is silent (the worker
   partition of `experience-add.sh`, g-306-418).
2. Only agents this box holds the live runner claim for, decided by
   `owncloud_sync._owned_agents_with_provenance()`, the call the write fence itself uses, so the two cannot
   disagree. Only provenance `live-claims` proves anything. `local-backend` is "not held" (no fence, so no
   relay to repair). `transient-error` and `unknown-machine` are "unproven": the pass says so and does not
   move the watermark.
3. Orphans only. The missing-`.md` and stem-mismatch branches never run here (an `.md` may simply not
   have arrived yet); a record whose front matter cannot be recovered is deferred to
   `core/logs/experience-reconcile-defer-<agent>.jsonl`, not guessed.
4. Orphan means in NEITHER index, `experience.jsonl` or `experience-archive.jsonl` (g-115-4570).
5. One local lock beside the watermark (stale after 300 s), so a reducer and an assistant seat on one
   box cannot register the same arrival twice: this path routes around the daemon's duplicate-id 409.

**The watermark** is a commit sha in a file under `.git`. A clone's first call seeds it at the `HEAD` it
sees and says so (`watermark seeded at <sha>; arrivals before it are not examined`). After that it moves
only past a pass that examined its whole range: an unproven claim, a failed append or a held lock leaves it,
and the next call retries the same range. A watermark that no longer resolves (history rewritten) is reset
with a `WARN` naming the commit.

**Reading the log.** Quiet when nothing needs saying. Otherwise `experience-reconcile: <agent>: N new
experience .md in <base>..<head>: registered R, deferred D, already archived-indexed A`, then one
`registered <id>` line per record (first eight). Confirm with `experience-read.sh --id <id>`.

**By hand.** `py -3 core/scripts/experience-reconcile.py --post-merge --repo . --watermark <file>` is a
dry-run that writes and seeds nothing; add `--apply` to write.

## Temporal Credit Fields (MR-Search)

Experience records support temporal credit propagation — when a later goal succeeds because of an earlier goal's research, the earlier experience gets credit. Inspired by MR-Search's discounted temporal credit: `A_{i,n} = Σ γ^(n'-n) × r̃_{i,n'}`.

Optional fields on experience records:

```yaml
enabled_by:                          # Causal enablers from prior experiences
  - experience_id: "exp-g-003-02-research"
    relationship: "provided_foundation"  # provided_foundation | corrected_approach | revealed_constraint
    temporal_distance: 3             # Number of goals between enabler and this success
temporal_credit: 0.0                 # Accumulated backward credit from downstream successes
```

- `enabled_by`: Set by Phase 4.27 when execution succeeds and retrieved context from a prior experience was causally helpful.
- `temporal_credit`: Accumulated by Step 8.9 of state update — `credit = downstream_learning_value × 0.9^temporal_distance`.

**Note:** `source_reflection_id` is set on **reasoning bank and guardrail records** (not experience records) by Phase 6.5. Phase 4.26 reads it from those records to track which reflections produced helpful artifacts downstream.

Temporal credit informs strategy extraction (`/reflect-on-self` Patterns mode, Step 3): experiences with high temporal_credit represent "enabling strategies" that set up later success.

## Experience vs Journal

Both stores describe "things that happened," but at different granularities.
Experience = per-goal/hypothesis full-fidelity evidence. Journal =
per-session narrative summary. They are additive, not redundant. The full
comparison (unit, fidelity, structured refs, retrieval, archival, purpose)
lives in `core/config/conventions/learning-routing.md`.

Mnemonic: experience is evidence; journal is narrative.
