# Pattern Signatures JSONL Format

Pattern signatures use JSONL (one JSON object per line) with script-based access:

## File Layout
- `world/pattern-signatures.jsonl` — Live pattern signature entries

## Record Schema

**Canonical field list lives in `core/config/schema-registry.yaml`** (single source of
truth). The registry is what `schema-drift-sweep.py` validates against every week; edit
it when the live record schema changes, and update pseudocode in SKILL.md files in the
same change. The sweep catches anyone who forgets.

Quick reference (see registry for the full list):
- Core: `id`, `name`, `description`, `conditions`, `expected_outcome`, `created`, `status`
- Outcome tracking: `outcome_stats.{confirmed, total, accuracy}` — nested counters
- Utilization: `utilization.{retrieval_count, last_retrieved}`
- Optional: `category`, `capability_level`, `confused_with`, `tags`, `validation_status`

Legacy field names (`hit_rate`, `times_triggered`, `false_positive_rate`, `false_positives`)
were replaced by `outcome_stats.*` and are actively tracked for drift in the registry's
`stale_fields` map. DO NOT use these names in new pseudocode.

ID format: `sig-NNN` (regex: `^sig-\d+$`, open-ended per guard-1161@ayoai-mind; new IDs zero-padded to 3+ digits, but many legacy sub-3-digit record IDs exist, e.g. sig-8)
Valid statuses: `active`, `retired`, `contradicted`

## Script-Based Access (Exclusive Data Layer)
The LLM NEVER reads or edits `world/pattern-signatures.jsonl` directly. All operations go through scripts:

| Script | Purpose | Stdin |
|--------|---------|-------|
| `pattern-signatures-read.sh --active` | All active signatures | — |
| `pattern-signatures-read.sh --all` | All signatures, any status | — |
| `pattern-signatures-read.sh --id <id>` | Single signature by ID | — |
| `pattern-signatures-read.sh --summary` | Compact one-liner per signature: accuracy, category, a status that is not active | — |
| `pattern-signatures-read.sh --count` | Record count only, as `{"count": N}` | — |
| `pattern-signatures-read.sh --category <c> [--active\|--all]` | Signatures whose `category` or `conditions.category` is `<c>`; no match is `[]`, a missing store exits 1 | — |
| `pattern-signatures-add.sh` | Validate + append new signature; prints `content_key` right after `id` | JSON |
| `pattern-signatures-update.sh <id> [--expect-key <content_key>]` | Validate + replace signature; `--expect-key` asserts WHICH record the id means | JSON |
| `pattern-signatures-update-field.sh <id> <field> <value> [--expect-key <content_key>]` | Update single field; `--expect-key` asserts WHICH record the id means | — |
| `pattern-signatures-record-outcome.sh <id> <outcome>` | Append outcome + recalculate confidence | — |
| `pattern-signatures-set-status.sh <id> <status>` | Change signature status | — |

`content_key` and `--expect-key` (what they guard against, the error codes, exit 5): `reasoning-guardrails.md` § "Citing a record across a re-id".

The read script refuses unknown flags (g-115-4733) and a `--category` that is empty or paired with `--id`, `--summary` or `--count` (exit 2).

The daemon serves them: `mind_api/src/world/pattern_signatures.py` (reads), `pattern_signatures_write.py`
(record-outcome) and `/v1/store/*` with `mind_api/src/store_registry.py` (every other write).
