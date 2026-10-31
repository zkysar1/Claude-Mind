# Rationale: Forge-Ready Goal Outcome Wording

Referenced from the forge-ready goal-building blocks of
`.claude/skills/aspirations-evolve/SKILL.md` (Step 9, forge check),
`.claude/skills/aspirations-spark/SKILL.md` (forge awareness) and
`.claude/skills/reflect-on-outcome/SKILL.md` (gap detection). Explains why all
three file one disposition-neutral outcome, and records the prose that moved
here to keep the two loop skills byte-neutral.

## Why the outcome is disposition-neutral

forge-skill's Extension before forge rule makes extension the default
disposition: the gap is recorded satisfied-by-extension, with no new SKILL.md
and no new registry entry. A forge goal whose outcome demands `forged` (a
registered skill, a `gap_ref`, a gap status of `forged`, or a SKILL.md
file_check) cannot close that way as written, and its verification fails on a
correct close. One goal carried a scripted check demanding `status == forged`
that returned rc=1 on a correct satisfied-by-extension close, and had to be
amended by hand.

The cause was filing-side: two of the three filer sites never specified a
verification at all, so each filing agent worded the outcome ad hoc, and the
third filed `New skill registered ... with forged: true` plus a SKILL.md
file_check. The set kept growing while the sites stayed as filed. Measured with
the loose test (open Forge-skill goals whose outcomes mention `forged` with no
`extension` and no `dismiss`): 23 of 84 at filing (2026-10-06), 44 of 110 on
2026-10-28, 33 of 92 on 2026-10-30. The test is a keyword match over outcome
text, so it counts a goal that is neutral in substance but not in words; read
each goal before judging it.

The wording is the disposition itself, recorded on the gap: `forged`,
`satisfied-by-extension` or `dismissed`. All three sites carry the same string
so one grep (`satisfied-by-extension or dismissed`) shows each site is covered.
The reflect-on-outcome template also drops its SKILL.md file_check for the same
reason: an extension close has no SKILL.md, so the check would fail a correct
close.

## Why some prose moved here

The two loop skills sit under the Tier-1 no-growth ratchet
(`core/config/conventions/hot-path-size-budget.md`), and reflect-on-outcome is
over its on-demand ceiling, so adding the outcome wording had to be paid for in
the same commit. Two passages were relocated rather than deleted:

- Both evolve and spark said why the origin_signal has NO datestamp suffix: a
  datestamped variant defeats the duplication-gate's Strategy-1 exact match
  against the canonical form (incident g-115-2279-vs-g-307-54, found by
  g-115-2284). The rule itself is unchanged: `idea:forge-ready-{gap.id}`, exact.
- Spark's add line said it uses `aspirations-add-goal.sh --source`, which
  replaces `aspirations-update.sh` at that site so the goal-duplication-gate
  baseline fires there too, matching Step 9.

## Cross-references

- g-115-5533 — the Extension before forge rule this wording stops contradicting
- g-363-183 — the goal whose `status == forged` check failed a correct close
- g-363-185 — the fix that made the three sites neutral
- `core/config/rationale/forge-skill-gates.md` — sibling forge-lane rationale
- `core/config/conventions/hot-path-size-budget.md` — the ratchet that required the relocation
