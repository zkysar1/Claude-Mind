# Micro-Hypothesis Void Path (g-115-16985)

The micro-hypothesis slot has no expiry: a micro whose `resolves_when` names a
goal that is terminal-and-gone, or a micro simply older than any signal that
would still arrive, would otherwise sit in the pending set forever and drag the
slot's bound (cap + FIFO eviction order) toward stale rows. The `micro-void`
subcommand of `core/scripts/reflect-bookkeeping.sh` gives that pending set an
expiry / void / hand-off path.

## Why a void is not a score

A void is an EXIT, not a verdict. A voided micro is counted in its own
`voided_all_time` bucket (a grow-only counter); it NEVER enters
`confirmed_all_time` / `corrected_all_time`, never enters `total_all_time`, and
never enters the accuracy denominator. Accuracy is
`confirmed / (confirmed + corrected)` and is unchanged by voids. This keeps the
micro-accuracy report honest: voids are "the signal never arrived", not "the
claim was wrong".

## The two branches (mutually exclusive — one per invocation)

- `--older-than-days N` — void unsettled micros whose `_item_ts` is older than
  N days (age-based expiry).
- `--resolvers-gone` — void unsettled micros whose resolver goals are ALL
  terminal-and-gone (`skipped`, `expired`, `decomposed`, `superseded`) or have no
  row at all (status `None`). An evicted goal comes back as a census row that
  holds `terminal_status` and no `status`, and that value is read, so an evicted
  completed goal keeps its micro. A micro has resolver goals only when its
  `resolves_when` names a goal id: a goal named only by `consumer` is what uses
  the verdict, not what produces the signal. When `resolves_when` names one, the
  `consumer` ids count too, so a live consumer keeps the micro (g-378-19601).

`--dry-run` computes and reports the candidates and writes nothing. The two
branches are refused together (`both_branches`); a missing branch, a bad
`--older-than-days`, or `no_candidates` (nothing to void — a clean no-op, not an
error) all exit rc 2 with nothing written.

## Stamps and counting

Each voided micro is stamped `outcome: "voided"`, `void_reason`, `voided_at`,
`voided_via: "micro-void"` and STAYS in the slot. Step 4's `--apply`
(`batch-micro --apply`) then counts it into `voided_all_time` and prunes it.
`coordination_merge.py` needs no change: its numeric-MAX merge already covers
the new counter.

## Report separation

`batch-micro` (the read-only report) separates the slot into settled, voided and
pending counts, so the micro-accuracy report never conflates a void with a
settle or a live pending micro.