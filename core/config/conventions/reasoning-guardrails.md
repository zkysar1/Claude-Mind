# Reasoning Bank JSONL Format

Reasoning bank entries use JSONL (one JSON object per line) with script-based access:

## File Layout
- `world/reasoning-bank.jsonl` — Live reasoning bank entries

## Record Schema
Required: `id`, `title`, `type`, `category`, `content`, `applies_to`, `created`
Defaults: `status` ("active"), `when_to_use` ({"conditions": [], "category": ""}), `utilization` (zeros; `times_followed` and `times_followed_worked` are optional and written only for a Mind with a body: `body-manners.md`, "Use counts")
Optional: `source_goal`, `source_hypothesis`, `tags`, `related_entries`, `experience_ref`, `preventive_guardrail`, `entry_type`, `poignancy`, `regression_check`

`when_to_use` has ONE shape to write: `{"conditions": ["<the situation that should
surface this entry>", ...], "category": ""}`, the default `store_registry.py` fills in for
this store and for guardrails. A bare string is the legacy shape: 4,901 of 11,056 active
entries carried one on 2026-09-23. Retrieval reads both (g-115-10666); add no more strings.

`applies_to` (one of `any`, `framework`, `domain`, `specific`) scopes the
lesson: `any` = cross-cutting methodology, `framework` = this framework's
skills / scripts / gates, `domain` = the agent's deployment domain,
`specific` = single-incident. Required on input — `reasoning-bank-add.sh`
rejects records missing it.

`experience_ref` (format `exp-SLUG`, see `experience.md`) links the lesson
to the full-fidelity trace it was learned from. Completes the evidence
chain `guardrail → reasoning bank → experience → goal`. Optional — may be
null when the lesson is user-provided or not tied to a specific execution.

`preventive_guardrail` is intentionally dual-purpose:

- **Linked form**: a `guard-NNN` ID (optionally a comma-separated list
  like `"guard-340@ayoai-mind,guard-341@ayoai-mind"`) pointing at already-filed guardrails that
  enforce the RB entry's lesson.
- **Candidate form**: prose describing the rule that *should* become a
  guardrail but has not been filed yet (e.g., rb-464@ayoai-mind's "guard-stale-narrative
  (to be filed): ..."). This is a backlog signal — the author is capturing
  the rule text inline so it can be filed later in a guardrail-mining pass.

Both shapes are schema-valid. The `learning-routing-audit.sh` script classifies
them at read time: linked-form IDs that don't resolve are true drift; prose
values surface under `guardrail_candidates_unfiled` as an opportunity queue,
not a schema error. Mining candidate-form prose into real guardrails drains
the queue over time without forced migration.

ID format: `rb-NNN` (regex: `^rb-\d+$`, open-ended per guard-1161@ayoai-mind; new IDs zero-padded to 3+ digits, but legacy sub-3-digit record IDs exist, e.g. rb-1@ayoai-mind)
Valid types: `success`, `failure`, `user_provided`
Valid statuses: `active`, `retired`
Valid `entry_type`: `procedure` (or null — the default)

### `regression_check` — the lesson admission check (both stores)

Written by the **Lesson Regression Check** (`lesson-regression-check.md`) before a Step 2.5
lesson is saved: the lesson is judged against up to five recent solved goals of
its category, narrowed once if it would have broken one, and withheld if it still
would. Shape: `{"verdict": "pass"|"narrowed"|"no_cases", "checked": N, "cases":
[...], "narrowed_for": [...]}`. `checked` is the number of past goals judged (0
only with `no_cases`, more than 0 otherwise); `narrowed_for` is required with
`narrowed` and lists the experience ids (or `falsification`) that forced the
narrowing; `cases` is optional; any other key is refused. Absent or null means the
record was written without the check, which is every record before it existed.
Allowlisted on guardrails without a default; validated by
`_validate_regression_check`, kept verbatim in `core/scripts/reasoning-bank.py` and
`mind_api/src/store_registry.py`. Tests: `core/scripts/tests/test_regression_check_field.py`.

### `entry_type` — optional reasoning-bank taxonomy (g-306-11)

`entry_type` is an OPTIONAL tag that classifies an entry by SHAPE, orthogonal
to `type` (success/failure) and `category` (the topic):

- **null** (default) — an ordinary reasoning lesson (heuristic, diagnostic,
  causal insight). The overwhelming majority of entries.
- **`procedure`** — a reusable, repeatable MULTI-STEP how-to: an ordered
  sequence of steps to follow when a recurring class of task appears (e.g.
  "to add an optional field to a daemon-mirrored store: update both validators
  verbatim-in-sync, both defaults, then the retrieve filter + wrapper + doc +
  tests"). Set this only when `content` actually spells out reusable steps.

Additive + null-safe: the RB validator has no unknown-field gate, and entries
written before this field existed read back as null. **NO embeddings, NO new
store** — `entry_type` is a single optional string on the existing JSONL
record. Set it at write time by including `"entry_type": "procedure"` in the
`reasoning-bank-add.sh` stdin JSON; retrofit an existing entry with
`reasoning-bank-update-field.sh <id> entry_type procedure`.

**Retrieval filter**: `retrieve.sh --entry-type procedure --category <cat>`
restricts the returned `reasoning_bank` + `meta_lessons` to procedure-tagged
entries (filter applied before sort/cap/counter-bump, so non-procedure
entries' `retrieval_count` is never polluted). Omitting `--entry-type` is the
default and returns all entry types unchanged. Producers: `/aspirations-spark`
Phase 6.5 (general pattern capture) and `/aspirations-state-update`'s
procedure-encoding step (reusable multi-step procedures specifically).

## Script-Based Access (Exclusive Data Layer)
The LLM NEVER reads or edits `world/reasoning-bank.jsonl` directly. All operations go through scripts:

| Script | Purpose | Stdin |
|--------|---------|-------|
| `reasoning-bank-read.sh --active` | All active entries | — |
| `reasoning-bank-read.sh --id <id>` | Single entry by ID | — |
| `reasoning-bank-read.sh --category <cat>` | Entries by category | — |
| `reasoning-bank-read.sh --type <type>` | Entries by type | — |
| `reasoning-bank-read.sh --summary` | Compact one-liner per entry | — |
| `reasoning-bank-add.sh` | Validate + append new entry; prints `content_key` right after `id` | JSON |
| `reasoning-bank-update-field.sh <id> <field> <value> [--expect-key <content_key>]` | Update single field; `--expect-key` asserts WHICH record the id means (see "Citing a record across a re-id") | — |
| `reasoning-bank-increment.sh <id> <field> [--expect-key <content_key>]` | Atomic increment of utilization field; `--expect-key` asserts WHICH record the id means (see "Citing a record across a re-id") | — |
| `utilization-correct.sh --store <s> --id <id> --counter <c> --reason <why> [--by N]` | Correct a MIS-CREDITED utilization counter (both stores) — see “Correcting a mis-credit” below | — |

The daemon serves them: `mind_api/src/world/reasoning_bank.py` (reads) and `/v1/store/*` with
`mind_api/src/store_registry.py` (writes). `utilization-correct.sh` runs `core/scripts/_utilization_correct.py`.

**Response shape differs BY FLAG — three shapes, one wrapper.** Measured
2026-08-02 (zeta): `--id` returns a **BARE record dict** (25 keys, no
wrapper); `--category` and `--recent N` return a **bare JSON LIST of record
dicts** (no `{"reasoning_bank": [...]}` envelope); `--summary` is **not JSON at
all** (one-liner text — `json.load` raises). The identical split holds for
`guardrails-read.sh` below (`--id` bare dict; `--category` / `--active` bare
list; `--summary` non-JSON).

This matters because the two failure directions are asymmetric. A parser
written as `d.get("<store>") if isinstance(d, dict) else d` appears to work —
its `else` branch silently carries the list cases — while the `--id` case falls
into the dict branch, finds no envelope key, and yields `None`, which reads as
**"record not found"** for a record that exists. That is a false negative about
your own store, and it looks exactly like a real absence. Observed twice within
ten minutes during one felt-sense sweep: `guard-2260@ayoai-mind`, `guard-1719@ayoai-mind` and
`guard-1870@ayoai-mind` were each declared absent and were all present. Print the shape
before parsing (guard-2298@ayoai-mind), or accept all three shapes explicitly. The tables
here list FLAGS, not shapes — do not infer one from the other (guard-2301@ayoai-mind).

---

# Guardrails JSONL Format

Guardrails use JSONL (one JSON object per line) with script-based access:

## File Layout
- `world/guardrails.jsonl` — Live guardrail entries

## Record Schema
Required: `id`, `rule`, `category`, `trigger_condition`, `source`, `created`
Defaults: `status` ("active"), `utilization` ({`times_active`: 0, `times_skipped`: 0, `times_helpful`: 0, `times_noise`: 0, `retrieval_count`: 0, `utilization_score`: 0.0}). Authoritative field list: `core/scripts/reasoning-bank.py` `UTILIZATION_COUNTERS`. No top-level `times_triggered` — that field belongs to `pattern-signatures.jsonl`, not guardrails.
Optional: `tags`, `title`, `when_to_use`, `severity`, `action_hint`, `phases`, `context_triggers`, `trigger_pattern`, `experience_ref`, `source_reflection_id`, `auto_flagged_for_review`, `next_review_eligible_at`, `valid_from`, `valid_to`, `retirement_date`, `retirement_reason`, `enforced_by`, `regression_check` (shape: see the reasoning bank's `regression_check` section)
`when_to_use` takes the reasoning bank's one shape, `{"conditions": [...], "category": ""}` (see its Record Schema above).

`related_patterns` and `violation_history` are **NOT** guardrail fields — `guardrails-add.sh` rejects both with `validation_failed: Unknown field(s)`. They were documented here in error. The authoritative allowlist is `GUARD_KNOWN_FIELDS` in `mind_api/src/store_registry.py` (~L301; its L487 raises the error), mirrored CLI-side in `core/scripts/reasoning-bank.py` (~L195) — extend BOTH in sync or not at all.

`related_patterns` is not merely unlisted, it is *deliberately* excluded: the `reasoning-bank.py` comment above the allowlist names it among the fields that "drifted into legacy records … their writers either don't exist anymore or write junk that health metrics downstream can't interpret" (alongside `type`, `context`, top-level `times_triggered`, `phase`, `applies_to`, `content`, `evidence`). Measured 2026-07-26 (g-335-266): across 1279 active guardrails `related_patterns` appears on **1** legacy record and `violation_history` on **0** — the same pre-validator stray class as the `times_triggered` note above.

To cross-link a guardrail to reasoning-bank entries, put the IDs in `tags` or name them inline in the `rule` text. (`related_entries` is the **reasoning-bank** record's linkage field — that is the one this line was likely confused with.)

`experience_ref` (format `exp-SLUG`, see `experience.md`) links the
prescriptive rule to the full-fidelity trace it was learned from. Same
schema and semantics as on reasoning-bank records. Optional.

`enforced_by` (g-306-572) names the gate(s) that MECHANICALLY check the rule — the
difference between a guardrail that is retrieved and one that is enforced. A string or a
list of strings, each a repo-relative path to the gate (`core/scripts/<name>.py`, with an
optional `:line`, `::name` or `#anchor`) or a hook name. null, absent, `""` and `[]` all
mean **honor-system**: nothing but a reader's memory checks the rule. The words
`honor-system` and `none` are not a gate. A wrong type is refused (`Invalid enforced_by`)
and never coerced. Set it with `guardrails-update-field.sh <id> enforced_by
core/scripts/<gate>.py` (several: a JSON list, `'["a/b.py","c/d.sh"]'`); clear it with
`null` or `[]`. It is allowlisted in BOTH validators WITHOUT a default, like `encoded_by`:
a default would backfill a null onto every historical guardrail a later path rewrites.
Only a path containing `/` can be checked: the census reads a path that does not exist as
`stale-gate`, and a bare file name or hook name as `gated-unverified`.

`guardrail-enforcement-census.sh [--json] [--honor-system-only] [--created-since STAMP]`
(read-only) lists every guardrail that carries an owner or user directive with its
enforcing gate or `honor-system`.
The population is a user-origin tag, a speech-act phrase in `source` ("user directive",
"owner ruling", …), or a rule that opens `STANDING` and names an owner, user, grant or
directive. Each row also lists the non-test files that cite the id, a hint for backfilling
`enforced_by` and never a verdict. `--created-since STAMP` (a date or
`YYYY-MM-DDTHH:MM:SS`, boundary inclusive) lists only rows created at or after STAMP, so a
recurring caller sees what is new since its own last run. A row with no usable `created`
is excluded and counted, and the summary's `created_since` entry closes the partition
(`rows + older + created_unknown = candidates`). It is a window over the listing, not a
stored baseline: a ratchet over a legitimately growing population pins at REGRESSED and
stops detecting (rb-10903@ayoai-mind). Definition and measured boundary:
`core/scripts/guardrail_enforcement_census.py`.

ID format: `guard-NNN` (regex: `^guard-\d+$`, open-ended per guard-1161@ayoai-mind; new IDs zero-padded to 3+ digits, but legacy sub-3-digit record IDs exist, e.g. guard-97@ayoai-mind)
Valid statuses: `active`, `retired`

## Script-Based Access (Exclusive Data Layer)
The LLM NEVER reads or edits `world/guardrails.jsonl` directly. All operations go through scripts:

| Script | Purpose | Stdin |
|--------|---------|-------|
| `guardrails-read.sh --active` | All active guardrails | — |
| `guardrails-read.sh --id <id>` | Single guardrail by ID | — |
| `guardrails-read.sh --category <cat>` | Guardrails by category | — |
| `guardrails-read.sh --summary` | Compact one-liner per guardrail | — |
| `guardrails-add.sh` | Validate + append new guardrail; prints `content_key` right after `id` | JSON |
| `guardrails-update-field.sh <id> <field> <value> [--expect-key <content_key>]` | Update single field; `--expect-key` asserts WHICH record the id means (see "Citing a record across a re-id") | — |
| `guardrails-increment.sh <id> <field> [--expect-key <content_key>]` | Atomic increment of utilization/trigger field; `--expect-key` asserts WHICH record the id means (see "Citing a record across a re-id") | — |
| `guardrail-enforcement-census.sh [--json] [--honor-system-only] [--created-since STAMP]` | Read-only census: owner/user-directive guardrails with their `enforced_by` gate or `honor-system` | — |
| `utilization-correct.sh --store <s> --id <id> --counter <c> --reason <why> [--by N]` | Correct a MIS-CREDITED utilization counter (both stores) — see “Correcting a mis-credit” below | — |

All backed by the `core/scripts/guardrails-*.sh` wrappers above (Python 3, stdlib only). Direct read/write of `world/guardrails.jsonl` is prohibited — use the wrappers exclusively.

## Designated minter (g-115-14785)

**Where a deployment names ONE box that mints reasoning-bank and guardrail ids, every other box is refused before an id is allocated.** Two boxes that each mint "the next number" clash at the cross-box merge: `coordination_merge` keeps the earlier-created record at the number and re-ids the loser with `displaced_from`, and every citation of the loser's old id then points at a different record (standing stores carry it on 15 of 14,438 reasoning-bank records and 30 of 7,437 guardrails, measured 2026-11-21 as cumulative shares). The setting is `MIND_API_DESIGNATED_MINTER` in the box's `.env.local`, whose value is the minter's `MACHINE_ID` (the identity `_session_telemetry._machine_id()` resolves: MACHINE_ID, else the hostname); the daemon loads it through its explicit allowlist and reads it per request, so recycle the daemon after editing `.env.local`, and put the same value on every box. Unset, empty or blank means no gate and behaviour exactly as before, and every ambiguity fails open: an identity that cannot be resolved, or any error in the verdict, allows the write, and the only refusal is a SET minter that differs from a RESOLVED identity (case-insensitive after strip). The check sits in `store.append()` above both ways of minting (the allocator and a caller-supplied id), so `reasoning-bank-add.sh`, `guardrails-add.sh`, `knowledge-edit-apply.py` and a raw POST all meet it; it answers HTTP 403 `designated_minter_only` with the facts (store, this box's id, the minter's) and one line naming the route, takes no lock and leaves the store byte-identical. The route off a non-minter box is to hand the lesson over: from a worker Body a capture lane (`wm-append.sh spark_capture` for a lesson, `encoding_capture` for a fact), otherwise an Encode goal that carries the verbatim text and is cited by title; `knowledge-edit-apply.py` already leaves a refused record in `processing/` for the operator. Where this box must mint anyway, `--override-minter "<why>"` on either add script (a bare flag is a usage error) lets the write land and, after the commit, appends one shape-2 row to `override-bypass-ledger.jsonl` (`gate: designated-minter-gate`, `context` carrying the store, this box's id, the configured minter and the persisted record id; `slots_filled` absent, see `gate-overrides.md`) plus one gate-firing row; the refusal line deliberately does not name the flag (guard-5502@ayoai-mind). A renamed minter box is refused until the setting is re-pointed, and the override covers the gap. Goal ids are out of scope: `_allocate_goal_id` is per-aspiration max-plus-one from the box's own view, a goal carries an immutable `alloc_nonce` that the merge keys first, and filing from several boxes is by design (7 of 5,408 live goals carry `displaced_from`); a unique-per-box goal allocation is a separate unit. Registry entry: `designated-minter-gate` in `core/config/gates.yaml`; tests: `mind_api/tests/test_runtime_store_designated_minter.py` and `mind_api/tests/test_wrapper_designated_minter.py`.

## Citing a record across a re-id (g-115-11557)

**An id is a record's address, not its identity, and a cross-box merge can move the address.** `coordination_merge` keeps the earlier-created record at a clashing number and re-ids the other with `displaced_from: <old id>`, so an author who cites the old id afterwards points at the OTHER record, and a write by that id used to land there silently. Three things close it. (1) Every add script (`reasoning-bank-add.sh`, `guardrails-add.sh`, `pattern-signatures-add.sh`, `spark-questions-add.sh`) prints a `content_key` right after the `id`: 16 hex characters, the hash of the store's merge-identity fields (`created` + `title` for reasoning-bank, `created` + `rule` for guardrails, `created` + `name` for pattern-signatures, `text` for spark-questions). It is computed from the stored record and never stored, so it survives a re-id, counter bumps and content edits, and changes only when an identity field does. Keep it with the id you cite. (2) `--expect-key <content_key>` on a by-id write wrapper (`*-update-field.sh <id> <field> <value>` for reasoning-bank, guardrails and pattern-signatures; `*-increment.sh <id> <field>` for reasoning-bank and guardrails; `pattern-signatures-update.sh <id>`, the full replace) asserts which record the id means: when the record the id holds now has another key, the daemon answers 409 `expect_key_mismatch` and writes nothing, naming the record the id holds and each re-id'd successor with its key, so the author re-issues against the id the successor now carries (the successor's own key then passes). (3) Without `--expect-key`, a write by an id that has a re-id'd successor is refused 409 `displaced_id_unasserted` (nothing written) instead of landing on whichever record holds the id; an id with no successor behaves exactly as before. A write allowed on a displaced id (the right key) carries a `_displacement_notice` in its RESPONSE only. HTTP 400 `invalid_expect_key` means the value is not 16 hex characters; 400 `expect_key_unsupported` means the store has no identity fields (the journal). A daemon that predates the parameter ignores it and answers 200, so a caller that sent a key must see proof the compare ran: the daemon echoes `precondition{checked, expect_key}`, the wrapper prints `[<script>] precondition_checked record-key=<key>` on stderr, and it exits 5 when the echo is missing or names another key (the write HAS landed then; restart the daemon so it loads this release, guard-5505@ayoai-mind). Scope (g-115-15964): the set-field, replace, merge and increment routes of these three stores carry the assertion; update-by-id on goals does not yet. `merge` has no wrapper for them (its one wrapper, `journal-merge.sh`, serves the journal, which has no identity fields and refuses the flag with exit 2), so it is reachable only as `expect_key` on a raw POST. Two limits, both pinned by test. The counter spool lane (`UTILIZATION_COUNTERS_SPOOLED=1`) takes a `utilization.*` increment before any store read and so cannot check an id: an ASSERTED increment skips the lane and is checked and written directly, an unasserted one is still spooled unchecked. And `citation-credit-sweep.py` cites bare ids and cannot assert, so it skips an id the daemon refuses as `displaced_id_unasserted` and goes on, while any other refusal still aborts it as an outage. `utilization-feedback.py` is the caller that can answer the refusal (g-306-747, g-306-784): its ids come from a retrieval that read the store, so on a `displaced_id_unasserted` it repeats the call ONCE with the content key the refusal names as the holder's, requires the `precondition` echo above, and never asserts first (an asserted increment skips the spool lane, guard-7991@ayoai-mind); the increment and the `auto_flagged_for_review` set-field write that follows it are answered the same way, so the flag lands on the record that holds the counter; what did not land is counted and printed as ONE line per close, not one per id. Tests: `mind_api/tests/test_store_set_field_displacement.py`, `mind_api/tests/test_store_displacement_by_id_routes.py`, `mind_api/tests/test_wrapper_content_key.py`, `mind_api/tests/test_wrapper_expect_key_by_id_routes.py`, `core/scripts/tests/test_update_field_expect_key.py`, `core/scripts/tests/test_increment_replace_expect_key.py`, `core/scripts/tests/test_citation_credit_sweep.py`, `core/scripts/tests/test_utilization_feedback_displaced.py`, `mind_api/tests/test_utilization_feedback_displaced_daemon.py`, `core/scripts/tests/test_utilization_feedback_flag_displaced.py`.

## Correcting a mis-credit (g-115-4349)

Counters are increment-only. A wrong `times_helpful` / `times_cited` credit
therefore used to be **permanently uncorrectable through the sanctioned API** —
`*-update-field.sh` refuses a dotted path (`utilization` is a nested dict), and
these counters feed retirement scoring (`utilization_score_v2`), so a mis-credit
is not cosmetic.

```bash
bash core/scripts/utilization-correct.sh --store guardrails --id guard-352@ayoai-mind \
    --counter times_helpful --by 1 \
    --reason "credited on a citation that named the wrong entry"
```

One wrapper serves BOTH stores (`--store reasoning-bank|guardrails`); the counter
name comes from `UTILIZATION_COUNTERS`, and `--by` is the POSITIVE number of
credits to remove. Unknown flags, unknown counters and a non-positive `--by` are
each refused with exit 2 and a reason — deliberately unlike the sibling
`*-increment.sh` wrappers, whose catch-all flag branch discards flags silently.

**A correction is an increment of a monotone `<counter>__corrected` sibling, not
a negative delta, and that is measured rather than stylistic.**
`coordination_merge.merge_utilization_counters` reconciles the sidecar by taking
a per-counter **MAX** across boxes — "MAX never loses an increment, it can only
fail to gain one", per its own docstring. A decrement is exactly what MAX
discards, silently, at the next cross-box merge. Every layer *below* that merge
already accepts a signed delta (`_utilization_store.record_increment`,
`utilization-flush.apply_deltas`), which is what makes `--by -1` look correct in
review: it works perfectly on one box and is reverted everywhere else.
`_utilization_store.apply_corrections` subtracts the sibling at read time, so
`utilization_of()` returns the netted value and no consumer changes.

Each correction appends a who/why row to `world/utilization-corrections.jsonl`
(append-only, merge-registered, one random `correction_id` per row). The ledger
is written BEFORE the counter write: a row with no counter change is visible and
self-correcting, whereas an applied-but-unaudited correction is invisible
forever — a counter that can be freely decremented is a counter that can be
quietly laundered.

**Reading the result: `guardrails-read.sh --id <id>` will NOT show it.** The
record's embedded `utilization` block is FROZEN by design post-cutover
(g-358-05); counters live in the `<kind>-utilization.jsonl` sidecar. Read the
effective value through `_utilization_store.utilization_of(rec, counters)`, which
applies the correction. And the endpoint whitelist lives in daemon code, so a
freshly-added counter name is only live after the daemon reloads — which happens
on COMMIT, not on edit (guard-4804@ayoai-mind).

---

# Guardrail Check Script Access

Guardrail matching is implemented by `core/scripts/guardrail-check.py`. The script
deterministically matches active guardrails against context/outcome/phase filters
using keyword matching on guardrail text fields. Replaces manual LLM matching.

| Script | Purpose | Stdin |
|--------|---------|-------|
| `guardrail-check.sh --context <infrastructure\|local\|any> [--outcome <succeeded\|failed\|any>] [--phase <post-execution\|pre-selection>] [--dry-run]` | Match guardrails against filters | — |

Output: JSON with `matched` array (each entry: `id`, `rule`, `category`, `action_hint`) and `matched_count`.
`action_hint` is the FIRST `*.sh` token in the rule's prose plus an optional subcommand word and one numeric flag (`extract_action_hint`, `ACTION_HINT_RE`; e.g., `domain-check.sh check --since 30`). It is a lead to a script the rule MENTIONS, not a vetted command: it can name a script the rule forbids and never carries a key or component argument, so read it and do not run it verbatim (`core/config/rationale/guardrail-hint-loop.md`).
Side effects: increments `utilization.times_active` on matched (unless `--dry-run`). Pre-2026-05-09 also incremented `times_skipped` on every non-matching active record per call; the audit found this fired hundreds of times per session and inflated skip counters by 2-15x retrieval count, so the increment was removed. The semantically correct `times_skipped` writer is `reflect-bookkeeping.py` `cmd_utilization_delta` (LLM deliberation marks items as skipped). The `utilization-stats.py` exposure floor was simultaneously narrowed to `retrieval_count` alone — see that script's docstring.

All backed by `core/scripts/guardrail-check.py` (Python 3, stdlib only).

---

# Operational Gotcha Convention

Entries representing operational friction knowledge — error patterns, environment
quirks, debugging lessons, infrastructure footguns — SHOULD include the tag
`ops-gotcha` in their `tags` array. This applies to both reasoning bank and
guardrail entries.

Examples of operational gotchas:
- "Always use `export` for env vars when scripts call Python subprocesses"
- "Mock must patch at the import location, not the definition location"
- "Compact checkpoint file can exceed expected size after 50+ goals"

## Store Selection

- **Reasoning bank** for diagnostic gotchas ("when you see X, the cause is Y"):
  `type: "failure"` (self-discovered) or `type: "user_provided"` (told by user).
  Include the error pattern or symptom in `when_to_use.conditions`.
- **Guardrails** for prescriptive gotchas ("always do X" / "never do Y"):
  use `trigger_condition` to describe when the rule applies.

Both: include `"ops-gotcha"` in `tags`.

For routing beyond this RB-vs-guardrail pair (tree, pipeline, experience,
locators, journal, working memory, etc.), see
`core/config/conventions/learning-routing.md`. Multi-store encoding pairs
(e.g., RB + guardrail linked via `preventive_guardrail`) are documented there.

## Encoding Triggers

Operational gotchas are encoded by three paths:
1. **Phase 6.5 auto-detection** — structural keyword scan after goal execution (mandatory when signals present)
2. **`/respond` Step 7.5 OPS_GOTCHA** — when user shares operational friction knowledge
3. **Consolidation Step 0.7** — safety net sweep of session journal for unencoded error-then-fix patterns
