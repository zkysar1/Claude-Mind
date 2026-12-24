# Spark Questions JSONL Format

Spark questions use JSONL (one JSON object per line) with script-based access:

## File Layout
- `meta/spark-questions.jsonl` — Live spark questions and candidates

## Record Schema (Questions)
Required: `id`, `text`, `category`, `type`
Defaults: `status` ("active"), `times_asked` (0), `sparks_generated` (0), `yield_rate` (0)
Optional: `last_asked`, `last_yielded`, `tags`

## Record Schema (Candidates)
Required: `id`, `text`, `category`, `type`
Defaults: `status` ("candidate")
Optional: `proposed_by`, `proposed_date`

Two record types coexist in one file:
- Questions: `sq-NNN` (regex: `^sq-\d+$`, open-ended per guard-1161@ayoai-mind; zero-padded to 3+ digits)
- Candidates: `sq-cNN` (regex: `^sq-c\d+$`, open-ended per guard-1161@ayoai-mind)
Valid statuses: `active`, `retired`, `candidate`

## Script-Based Access (Exclusive Data Layer)
The LLM NEVER reads or edits `meta/spark-questions.jsonl` directly. All operations go through scripts:

| Script | Purpose | Stdin |
|--------|---------|-------|
| `spark-questions-read.sh --active` | All active questions | — |
| `spark-questions-read.sh --candidates` | All candidate questions | — |
| `spark-questions-read.sh --id <id>` | Single question by ID | — |
| `spark-questions-read.sh --category <a,b,...>` | Records in those categories; narrows `--active`/`--candidates`, alone filters all. Unknown category or unreadable store: exit 1 | — |
| `spark-questions-read.sh --brief` | With a list flag: only `id`, `category`, `text` per record | — |
| `spark-questions-read.sh --summary` | Compact one-liner per question | — |
| `spark-questions-add.sh` | Validate + append new question or candidate; prints `content_key` (the key of `text`) right after `id` | JSON |
| `spark-questions-update-field.sh <id> <field> <value>` | Update single field | — |
| `spark-questions-increment.sh <id> <field> [<id> <field> ...]` | Atomic increment (times_asked, sparks_generated). Several pairs are ONE locked rewrite (`/v1/spark-questions/increment-batch`); a missing or non-question id is skipped and named, exit 1 | — |
| `spark-questions-retire.sh <id>` | Set status to retired | — |
| `spark-questions-promote.sh <id> <new-id>` | Promote candidate to active question | — |

The daemon serves them: `mind_api/src/meta/spark_questions.py` (reads), `spark_questions_write.py`
(increment, promote) and `/v1/store/*` with `mind_api/src/store_registry.py` (every other write).
