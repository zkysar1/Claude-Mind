# Outcome Ledger

`world/knowledge/outcomes.yaml` names what the fleet must DEMONSTRATE: a capability proved at
a stated level, not a set of goals to finish. The owner authors it and it is written
rarely. When the file is absent every consumer below is inert.

## Schema

```yaml
outcomes:
  - id: oc-001                  # oc-NNN, unique
    statement: "One agent runs unattended in two environments and keeps what it learned."
    serves: "The vision line this outcome serves (outcome-ledger.sh why prints it)."
    required_level: organic     # the level at which the outcome counts as proven
    level: instructed           # the level demonstrated so far
    acceptance: "What must be observed, and how it is measured, to raise the level."
    proven_by: [asp-101]        # aspirations whose work DEMONSTRATES the outcome
    gates: [asp-102]            # aspirations that are polish until it is proven
    depends_on: [oc-000]        # outcomes that must be proven first; no cycles
    evidence:
      - {date: 2026-12-05, ref: g-101-07, level: instructed, note: "what was observed"}
    updated: 2026-12-05
```

| Field | Required | Notes |
|---|---|---|
| `id` | yes | `oc-NNN`, unique in the file |
| `statement` | yes | the capability, stated so an observer can say yes or no |
| `serves` | advised | the vision line it serves; `validate` warns when empty |
| `required_level` / `level` | yes | proof levels, below |
| `acceptance` | advised | the close gate quotes it in every refusal; `validate` warns when empty |
| `proven_by` / `gates` | no | lists of `asp-NNN`; one aspiration may not sit in both lanes of one outcome |
| `depends_on` | no | `oc-NNN` ids that exist in the file; cycles are errors |
| `evidence` | no | `{date, ref, level, note}`; a `level` above unproven needs an entry at that level (warning) |
| `updated` | no | ISO date of the last edit |

## Proof levels

`unproven` < `assumed` < `instructed` < `organic` < `sustained`

| Level | Meaning |
|---|---|
| unproven | not demonstrated |
| assumed | believed to work; never observed end to end |
| instructed | observed working when directed step by step |
| organic | observed working unprompted, inside normal operation |
| sustained | organic, repeated over time without regression |

An outcome is OPEN while `level` ranks below `required_level`. An unknown `level`
counts as unproven and an unknown or missing `required_level` as sustained, so a
typo keeps the outcome open; `validate` names both.

## Successor link

A proof attempt can fall short of `required_level` while its proving lane still holds live
goals that do not aim to raise the level. `ORPHANED` stays quiet then, so
`outcome-ledger.sh status` prints one more line:

```
  NO SUCCESSOR: newest evidence g-101-07 (2026-12-05) reads instructed, below organic, and no live proving-lane goal filed since carries serves_outcome: oc-001
```

It prints for an OPEN outcome whose newest evidence entry (latest `date`; of two on one
date, the later in the list) is below `required_level`, until some goal meets all four:

- it is in one of the outcome's `proven_by` aspirations;
- its status is `pending` or `in-progress`;
- its `serves_outcome` field names the outcome;
- its `created_at` is on or after the entry's date.

The goal that takes up the next attempt carries the link. Put `"serves_outcome": "oc-001"`
in the goal when filing it, or set it afterwards:

```bash
bash core/scripts/aspirations-update-goal.sh --source world <goal-id> serves_outcome oc-001
```

Only the field counts; the goal's wording is never read. A goal filed before the newest
entry does not count even with the field set, because it was planned without that result.

## Consumers

Every consumer reads through `core/scripts/_outcome_ledger.py`; none parses the file itself.

| Consumer | Reads | Effect while an outcome is OPEN |
|---|---|---|
| `goal-selector.py` criterion `outcome_alignment` | `proven_by`, `gates` | proving-lane goal +`prove_weight`; gated-lane goal -`gate_penalty` (recurring and `Unblock:` goals exempt); the row carries `outcome_alignment_reason` naming the outcome; the strategic-focus floor yields to a proving top pick, and the owned-redetection and reducer-only floors then yield to that yield (g-391-24); a banner reports an unreadable ledger, a criterion that is OFF, an ORPHANED outcome (zero live proving goals in the loaded queues) and a STARVED one (live proving goals, none of which the scorer returned for this runner: blocked, deferred, not yet due, claimed elsewhere or another lane's) |
| `gates/outcome_proof.py` (`outcome-proof-close-gate`) | `proven_by` | refuses to complete a proving aspiration, naming the outcome, its level against the required one, and its acceptance |
| `outcome-ledger.sh` | everything | `status [--json]` (levels, lane counts, `ORPHANED`, `NO SUCCESSOR`, `PREMATURE`), `why <goal-id>`, `validate` |

Config: `outcome_alignment` in `core/config/aspirations.yaml` (`enabled`, `prove_weight`,
`gate_penalty`, with the sizing arithmetic) and meta weight `outcome_alignment` (seed
1.0; a live meta without it is OFF, rb-215@ayoai-mind).

The close gate runs on every completion path: the daemon's complete and
complete-intent endpoints, its update endpoint when the body sets
`status=completed`, and `aspirations.py update-asp-field`. Absent ledger: inert. An
unreadable ledger holds only an aspiration its raw text names and passes every
other close with a warning; the selector treats it as 0.0 plus one banner line.
A ledger that is not UTF-8 (a UTF-16 save, a cp1252 quote) counts as unreadable,
and its raw text is then a lossy decode with NUL bytes dropped, so the ids it
names are still found.

## Override

`--override-outcome-proof "<why>"` on `aspirations-complete.sh` or
`aspirations-complete-intent.sh` (header `X-Mind-Override-Outcome-Proof`), or
`--override-all`, which fills this slot only when the per-gate value is unset
(`gate-overrides.md`). A used override is recorded in
`world/override-bypass-ledger.jsonl` as a `gate` record (no `slots_filled`) and in
`meta/gate-firings.jsonl` as `decision=override`. If the ledger row cannot be
written, the override still applies and the result carries a warning saying so.
`aspirations-update.sh` and the `update-asp-field` CLI carry no override; their
refusal names the wrappers that do.

## Editing the ledger

- Use the Edit tool on the existing file; never rewrite it wholesale and never script
  bulk writes. Writes are rare: an outcome added by the owner, evidence recorded, a
  level moved.
- Raise `level` only with an evidence entry whose `ref` names the measured artifact
  (a goal id, a commit, a tree node). Lowering it when a regression is observed is
  as valid as raising it.
- When an entry leaves the outcome below `required_level`, give the goal that takes up
  the next attempt `serves_outcome` (Successor link, above).
- Never move an aspiration out of `proven_by` to get a close past the gate; that
  is what the audited override is for.
- After every edit: `bash core/scripts/outcome-ledger.sh validate` must exit 0.
- The file sits inside `world/knowledge/`, an existing directory, so an agent Write
  may create it. Outcomes come from the owner: an agent adds one only to transcribe an
  owner directive, quotes that directive in the outcome's first evidence entry, and
  posts the addition to the decisions board.

## Rationale

Goal count is not capability. An aspiration closes when its goals are terminal, so
a lane can complete with its measured outcome unmet, and nothing in the queue then
works toward that outcome. Strategy written as prose reaches the selector only as
the aspiration ids it mentions, boosted flat, so the scorer cannot tell the lane
that proves a capability from the lane that polishes around it.

The ledger moves that distinction into data with two levers that pull in opposite
directions on the same fact. The selector criterion PULLS proving work up while an
outcome is open and slows polish that the open outcome gates. The close gate stops
the proving lane from closing on count. Either lever alone fails: a boost without
the gate still lets the lane drain and archive, and a gate without the boost leaves
the lane starved behind work that ranks higher.

Levels are ordinal so a demonstration can be recorded before the outcome is proven
(instructed before organic) without closing it, and `required_level` lets the owner
say how strong the proof must be. Explicit `proven_by` and `gates` lists, rather
than inferred categories, keep every effect auditable: `outcome-ledger.sh why`
names the outcome a goal serves and through which lane, and an ORPHANED outcome is
visible the moment its proving lanes run dry.

## Cross-references

- `core/scripts/_outcome_ledger.py`, `core/scripts/gates/outcome_proof.py`,
  `core/scripts/outcome-ledger.sh`, `core/scripts/tests/test_outcome_ledger.py`
- `core/config/gates.yaml` entry `outcome-proof-close-gate`
- `core/config/conventions/gate-overrides.md`, `core/config/goal-selection-algorithm.md`
