---
name: aspirations-curate-memory
description: "Daily curation flow for guardrails + reasoning bank. Each fire pulls 15 lowest-evidence guardrail candidates and 15 rb candidates from utilization-stats.py, walks them with a deterministic RETIRE/KEEP/REVISE/SKIP decision protocol (default RETIRE on zero-evidence + high exposure + age), writes exemption windows on KEEP, files Maintain goals on REVISE, and appends a batch entry to world/curation-log.jsonl. Use whenever the daily g-115-348 recurring goal fires, the user runs /aspirations-curate-memory directly, or the orchestrator hits a manual curation checkpoint. Internal sub-skill — slot in g-115-348's procedure block."
user-invocable: true
triggers: [curate-memory, curate-guardrails, curate-rb, daily-curation, curation-sweep, retire-low-evidence]
tools_used: [Bash, Read]
companion_scripts:
  - core/scripts/curate-memory.py
  - core/scripts/curate-memory.sh
  - core/scripts/utilization-stats.py
  - core/scripts/utilization-stats.sh
  - core/scripts/guardrails-update-field.sh
  - core/scripts/reasoning-bank.py
conventions:
  - reasoning-guardrails
  - learning-routing
minimum_mode: assistant
revision_id: "skill-bootstrap-aspirations-curate-memory-2d74a1"
previous_revision_id: null
---

# /aspirations-curate-memory — Daily Curation Sweep

Walks the bottom of the guardrail and reasoning-bank populations, retiring entries
that have accumulated no positive evidence over many exposures and time, keeping
those with recent signal, and routing genuinely-broken triggers to a Maintain goal.

This is the procedure that g-115-348 (daily, recurring, interval 24h) runs. The
agent can also invoke it directly when the curation-log shows a backlog.

## Why this exists

Audit on 2026-05-09 found 320 active guardrails and 693 active reasoning-bank
entries; 143 of the guards and 378 of the rb entries had zero positive evidence
(no helpful, no inferred, no active, no cited) across hundreds of LLM exposures.
No retirement protocol fired. The framework was additive without being subtractive.
This skill is the subtractive arm.

## Cadence

g-115-348 runs every 24h (interval_hours: 24). At 15 items/day per kind, the
guardrail population walks once in ~3 weeks; rb in ~7 weeks. After the first
sweep, the next_review_eligible_at exemption window self-throttles daily volume
to whatever has aged out (14d for zero-evidence, 30d for positive).

## Procedure

### Phase 0 — Load conventions

Bash: `load-conventions.sh reasoning-guardrails learning-routing` (no-op if already loaded).

### Phase 1 — Triage

```
Bash: bash core/scripts/curate-memory.sh triage --limit 15
```

`curate-memory.sh triage` pulls both candidate lists (guardrails, then rb;
sorted evidence asc, age desc, exposure desc), attaches each entry's FULL
record (`rule` or `title`, `trigger_condition`, `source`, `tags`), and adds:

- `doc_refs` — live framework docs naming the id exactly (CLAUDE.md,
  `.claude/skills`, `.claude/rules`, `core/config`; never `.history/`).
- `default_retire` — true when `evidence == 0`, `retrieval_count >= 200`,
  `age_days >= 60` and there is no doc reference.
- `decision` — pre-filled for the two fixed cases, `null` otherwise:
  a live doc reference → `KEEP` with `reviewed_valid: true` (guard-707:
  doc-referenced entries are load-bearing regardless of counters); auto-flagged
  with positive evidence → `KEEP` (the flag fired because --infer could not
  classify, but the evidence shows it IS used).

If both counts are 0: go to Phase 3 with an empty list (routine close —
population is caught up).

### Phase 2 — Decide each `null` entry

For each item with `decision: null`, read the full record in the triage output
and decide RETIRE | KEEP | REVISE | SKIP. A pre-filled decision may be
overridden when the record shows it is wrong.

**Default RETIRE** when `default_retire` is true AND there is no recent journal
or board citation of the rule's source or trigger keyword AND the rule is not
a hard safety invariant.

**KEEP if any of:**
- `times_cited > 0` or `times_active > 0` in the last 14 days
- The rule encodes a hard safety invariant (deletion / push to main /
  destructive-op gate) — even unused safety rules are kept (low-cost insurance)
- The rule is auto-flagged but the record still describes a real,
  currently-relevant invariant — agent judgment overrides the flag

Set `reviewed_valid: true` on a KEEP only when you read the full record AND
judged it durably valid: a live doc reference, or content that is a stable
framework-engineering invariant certain to stay relevant (an OS/shell gotcha,
a parser/subprocess-contract discipline, an architecture principle). A KEEP
that is merely "couldn't confidently retire" is provisional: leave it false.
(Why: evidence tracking counts retrieval-session citations, not the
background value of framework lessons, so a valid-but-uncited entry keeps
evidence 0 forever; a reviewed-valid KEEP earns the long window. g-115-2081.)

**REVISE** when the rule is correct but `trigger_condition` is wrong (too
narrow, too broad, names retired skills): give `reason` and `new_trigger`.

**SKIP** only if you genuinely can't decide in <60s; the entry resurfaces in
the next batch.

### Phase 3 — Apply

Pass every decision, pre-filled ones included, as one JSON object on stdin:

```
Bash: bash core/scripts/curate-memory.sh apply <<'JSON'
{"decisions": [
  {"kind": "guardrails", "id": "guard-NNN", "decision": "RETIRE", "reason": "<one line: why>"},
  {"kind": "rb", "id": "rb-NNN", "decision": "KEEP", "reviewed_valid": true},
  {"kind": "guardrails", "id": "guard-NNN", "decision": "REVISE", "reason": "<why>", "new_trigger": "<corrected trigger>"},
  {"kind": "rb", "id": "rb-NNN", "decision": "SKIP"}]}
JSON
```

The script refuses (exit 2, nothing written) a decision left `null`, a RETIRE
or REVISE without `reason`, a REVISE without `new_trigger`, an id decided
twice, or an id that is not an ACTIVE record of its kind. Then it writes:

| decision | writes |
|---|---|
| RETIRE | `status retired`, `retirement_date` today, `retirement_reason` |
| KEEP | `next_review_eligible_at` = today + 90d (reviewed-valid, evidence 0) / 14d (provisional, evidence 0) / 30d (positive evidence, from the live record); clears `auto_flagged_for_review` when set |
| REVISE | a Maintain goal under asp-115 (`Maintain: revise <id> trigger_condition`, the reason and corrected trigger in the description), then the 30-day KEEP |
| SKIP | nothing |

and finally appends the batch to `world/curation-log.jsonl` and writes the
journal line (`Curation sweep <date>: guard(retired N, kept M, revised K,
skipped S), rb(...). Auto-flagged cleared: F.`; "caught up — no candidates."
for an empty sweep) via `journal-append.sh --goal g-115-348` (`--goal` overrides
the id). `--dry-run` validates and returns the plan without writing. Exit 1
names each failed write; treat a store-lock message as advisory and re-run
next cadence.

`world/curation-log.jsonl` is MACHINE-LOCAL (per box): `_is_machine_local` in
`core/scripts/owncloud_sync.py` matches it through the world-root `*-log.jsonl`
rule, so the sync neither pushes nor pulls it. `backend-cat.sh head` therefore
reports `[DRIFT — local mirror differs from store]` for it permanently (the
remote copy is a frozen leftover): expected, not a fault, nothing to reconcile.
A box's log never shows a peer's sweep; the fleet-visible record is the
`progress_note` on g-115-348. The file is an append-only audit trail.

### Phase 6 — Done

Return to caller (g-115-348 completion path). The recurring goal closes via
`aspirations-complete-by.sh g-115-348` (it is the recurring closer; it takes only
--source / --key-finding — there is no --recurring flag).

## Edge cases

- **Empty candidate list** — Phase 1 returns 0 candidates. Phase 2 is skipped;
  Phase 3 with `{"decisions": []}` still appends an empty batch (audit trail
  showing the cadence fired) and journals "caught up — no candidates."

- **Lock contention on guardrails.jsonl / reasoning-bank.jsonl** — `_atomic_write`
  retries 8 times then falls through to in-place rewrite. Treat any write failure
  message in stderr as advisory, not fatal. Re-run the cycle next cadence.

- **All 15 candidates SKIP** — possible if the agent is context-poor and can't
  reliably judge any item. Phase 3 logs the skip count; do not retry within
  the same fire. Tomorrow's batch will surface the same items.

- **Auto-flagged item with positive evidence** — appears in candidate list because
  C.3 forces inclusion regardless of evidence. Triage pre-fills KEEP; apply
  clears the flag.

## Mode requirement

`minimum_mode: assistant` — the procedure performs writes (status changes,
exemption windows, Maintain goals, journal entries). Reader mode would refuse
all of those.

## Chaining

- Called by: g-115-348 (daily recurring goal under asp-115); user via `/aspirations-curate-memory`
- Calls: `curate-memory.sh`, which calls `utilization-stats.sh`, `guardrails-read.sh`,
  `reasoning-bank-read.sh`, `guardrails-update-field.sh`, `reasoning-bank-update-field.sh`,
  `aspirations-add-goal.sh` and `journal-append.sh`
- Does NOT call: `/aspirations`, `/aspirations-execute`, `/reflect` (those run
  outside this skill's scope; curate-memory is bounded by design)

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
The terminal action is the `curate-memory.sh apply` call in Phase 3, OR a `Bash: echo`
acknowledging completion when this skill is invoked from /aspirations during
g-115-348 execution. When called from inside the autonomous loop, control returns
to the orchestrator after the apply call.
