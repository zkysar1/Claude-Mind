# Rationale: /forge-skill Gates

Referenced from `.claude/skills/forge-skill/SKILL.md`. The structural WHY behind
forge-skill's gates, and the incident traces that motivated them — extracted so
the skill body fits the ≤500-line small-model budget (g-115-9041). The skill body
keeps the commands, the one-line imperatives, and the rb/guard ids; this file
keeps the reasoning. Time-anchored incident traces already in the reasoning bank
are referenced by id, not re-told (per `.claude/rules/rationale-extraction.md`).

## Why the confidence thresholds are not free-standing

The gate's thresholds are READ at run time, never restated.
`core/scripts/forge-gate-check.sh` (g-115-9042) takes each type's `forge_gate`
from `core/config/skill-gaps.yaml` `gap_types` (utility → CALIBRATE, analytical →
EXPLOIT) and the level scale from `core/config/tree.yaml` →
`domain_health.competence_mapping`, the SSOT (guard-1195 — capability_level and
confidence travel together in `_tree.yaml`), through
`core/scripts/backfill-tree-node-fields.py`'s own loader. It prefers the node's
stored `capability_level` string over re-deriving a level from `confidence`; for
a missing or off-scale level it uses that file's `_graduate_from_confidence`
(the highest threshold the confidence meets or exceeds). Retuning the mapping
therefore needs no SKILL.md edit.

Until g-115-9042 there was NO script for this type/confidence gate: the SKILL.md
text WAS the enforcement, so a wrong number silently authorized under-qualified
forges, and a small model misapplied the prose comparison in both directions
(2026-09-05). aspirations-evolve Step 9, aspirations-spark Phase 6.5 and
reflect-on-outcome each carried a second, untyped copy ("developmental stage >=
EXPLOIT (developing+)") that disagreed with the skill's typed gate. All four
sites now run the one script. It also runs the curriculum contract
(`curriculum-contract-check.sh --action allow_forge_skill`), a separate axis: the
contract gates whether forging is unlocked AT ALL at the agent's stage; the
type/confidence gate decides whether THIS gap clears its bar.

Gap records carry no category field, so the evolve, spark and reflect sites have
no category key. Without `--category` the script gates on the agent's
developmental-stage `tree_maturity`, compared on the scale that produced it
(`_competence.COMPETENCE_MAPPING`, whose values differ from tree.yaml's). That is
the fallback the Forge Criteria always named.

Two refusals are new at `/forge-skill` Step 1, because one gate now serves all four
sites:

- **Status.** Step 1 never read `gap.status`, while evolve and spark already
  skipped gaps whose status sets `suppresses_forge` in `gap_statuses` (forged,
  dismissed, satisfied-by-extension, deferred-to-goal). A forge goal for such a
  gap would re-forge a capability that is already shipped or was declined. It now
  BLOCKs and names the status.
- **Unrankable value.** `estimated_value` is ranked by its leading word only. A
  value that opens with prose instead of low|medium|high BLOCKs as unrankable,
  rather than leaving each reader to judge it. That reader-dependence is what
  pending g-318-157 tracks. Fix the value; do not widen the match.

At landing (2026-09-29, 285 gaps), 17 values were prose, and 5 live /forge-skill
goals targeted gaps the gate refuses.

Corrected 2026-07-25 (g-250-269): the parentheticals once read `>= 0.30` and
`>= 0.60`. Both were wrong and both erred LOW — an agent trusting the gloss would
forge BELOW the real bar. Caught live: `npc-intelligence` reads confidence 0.7429
/ capability_level CALIBRATE; the stale `>= 0.60` gloss said PASS for an
analytical gap, the real EXPLOIT threshold (0.75) said BLOCK, by 0.0071.

## The suppressing statuses and the registry cross-check (evolve Step 9, spark Phase 6.5)

aspirations-evolve Step 9 and aspirations-spark Phase 6.5 used to carry the
history below inline; the gate owns the checks now, so the history lives here.

**Test the whole set.** Four statuses suppress forging: three terminal ones
(`forged`, `dismissed`, `satisfied-by-extension`) and the non-terminal
`deferred-to-goal`. A filter that tests `status != "forged"` alone lets every
other suppressing status re-qualify its gap on every evolve pass: the forge goal
is re-filed, the duplication gate blocks it on the completed original via
`origin_signal_completed`, and the pass burns the same dead-end investigation
again. Observed 2026-07-27 on gap-026, whose `satisfied-by-extension` status
(the capability shipped as an extension to `tree-body-presence-audit.py` under
g-115-3237) was invisible to the one-value test.

**Why `deferred-to-goal` exists (g-115-4457, 2026-08-01).** gap-028's
description carried a DO-NOT-FILE directive naming its tracker (g-115-3767), and
a forge goal was filed anyway: every suppression gate read status or goal
records, none read the description. No status fit "resolution decided, tracker
still open", so the decision had no field. A decision no gate reads must be a
field, or it does not exist. The status carries a re-check obligation, which
`skill-gap-deferral-recheck.sh` runs (rules in its docstring; queue-local ids:
`gap-tracker-queue-local-ids.md`).

**Declared once (g-115-3517, 2026-08-02).** The vocabulary is
`core/config/skill-gaps.yaml` `gap_statuses`; `forge-gate-check.py` reads the
suppressing set from it, and `skill-gaps-validate.py` refuses an undeclared
status. The other readers keep pinned copies: the two skills (guard-426: a copy
with a pointer and a drift check, `test_forge_filters_name_every_declared_suppressing_status`)
and `coordination_merge.py` `_SKILL_GAP_TERMINAL` / `_gap_status_rank`
(`test_terminal_set_matches_declared_vocabulary`). Until g-115-4457 both skills
claimed to be "the only readers"; the merge handler was found only by grepping
the value, and a status missing there is reverted on merge when a peer box holds
the old value (guard-2283: a document's claim about its own completeness is an
unverified claim). Verify readers by grep, not by a list.

**Registry cross-check (g-326-09, 2026-07-16).** A gap's store status can lag:
gap-006 read `registered` for 11 days after another agent forged it, so evolve
filed a duplicate forge goal. `world/forged-skills.yaml` is the authoritative
cross-agent registry, so a row naming the gap in `gap_ref` BLOCKs it (reason
`registry`), and a registry that cannot be read BLOCKs every gap
(`registry-unreadable`, fail closed as for the contract). The skills used to grep
`gap_ref: {gap.id}`, which also matched a longer id with the same prefix and
treated a missing file as no match; the gate parses the rows and compares ids
exactly. The check is not waived for a user request.

## Typeless default — why utility (CALIBRATE), not analytical (EXPLOIT)

Decided g-115-3131 (2026-07-25, bravo): a gap with no `type` defaults to
`utility` (CALIBRATE), not `analytical` (EXPLOIT).

Evidence at decision time: 22 of 24 registered gaps carried no `type` at all, so
the default was the operative policy for 92% of the corpus, chosen by omission.
Classifying the 22 against the two `gap_types` descriptions in
`core/config/skill-gaps.yaml` (utility = "well-defined procedures… retrieval
workflows"; analytical = "requiring domain understanding… pattern recognition")
gave 20 utility / 2 analytical (the analytical two: gap-008 derives win-condition
semantics from recordings, gap-015 designs pre-registration thresholds). The old
default was inverted against ~91% of the population it governed.

Why it went unnoticed for 24 gaps: it errs STRICT, the safe direction. 790 of
1246 capability-bearing tree nodes (63%) already sit at EXPLOIT, so the harder
bar usually passed anyway — which is also why 9 typeless gaps were forged without
anyone noticing a gate had been applied by accident. It only bites a
utility-shaped gap in a CALIBRATE category, the narrow 0.50–0.75 band (the live
case: `npc-intelligence` at 0.7429).

Rejected alternatives: (a) *"the default is right and the historical forges were
under-gated"* — refuted on its premise: those forges cleared the STRICTER bar
because most categories are EXPLOIT; there is no under-gating to backfill away.
(b) *"retire the gate; category confidence is the wrong proxy"* — a real critique
(a category's maturity does not measure whether the agent understands the
specific procedure being mechanized), but retiring a gate with no replacement
trades a narrow false-block for an open door; filed separately.

Safety of lowering the default: the flip only matters for a gap that is BOTH
typeless AND in a CALIBRATE category. All 22 existing gaps were backfilled with an
explicit `type` in the same change, and the registration site in
`aspirations-spark` now sets `type` at gap-creation, so a typeless gap should be
rare. When one appears, `utility` matches the modal shape and explicit
`type: analytical` opts INTO the higher bar.

## Step 3.6 companion-script dogfood — why each guard exists

**Aggregate assertions (guard-1793).** If a suite carries a SUMMARY assertion as
its anti-vacuity guard, mutate against THAT ASSERTION ALONE — not the suite as a
whole. An aggregate summarises ONE axis, and a defect that corrupts a DIFFERENT
axis leaves it untouched, so it reads green through the exact bug it was written
to catch. Measured g-335-439: a `4 distinct floors across 4 fixtures` line stayed
green through two deliberate mutations that each reintroduced a real production
bug, because both corrupted the at-floor *enumeration* while leaving the *floor*
intact; only the per-fixture assertions fired. Test: re-run each mutation and
check whether the AGGREGATE moves — if it does not, it is not a health check, it
is a number that happens to be printed. Distinct from guard-1220 (self-supplied
expectation), guard-920 (wrong input shape), guard-1462 (absent layer).

**Fixture-seam exclusions (guard-1462).** Wherever the fixture is injected is a
silent scope declaration: everything UPSTREAM of the injection point is
structurally unfalsifiable by ANY fixture, and a green run announces nothing about
where that line fell. State the excluded layers explicitly in the forge log. The
common split is a script that both SELECTS records and INTERPRETS them — a seam
between the two tests only the interpreter, leaving enumeration, filtering,
ordering and the limit/cap with no coverage at all.

**The live run is a THIRD failure mode (g-250-269).** A forge followed Step 3.6
exactly — 7/7 fixtures including a valid two-way vacuity proof whose decisive pair
differed in exactly one field — and still shipped a real defect, because the
fixture substituted the payload AFTER enumeration. A non-session directory both
consumed a `--limit` slot and tripped the guard-1214 positive control, and no
fixture could reach that layer; one voluntary live run surfaced it in seconds.
This is distinct from its neighbours: guard-920 is the right layer with the wrong
input shape, guard-1220 is the right layer with a self-supplied expectation, and
this one is a layer that is not in the suite at all — so satisfying both of those
does NOT protect you here. The live run ADDS to the fixtures: they prove the interpreter
discriminates; the live run proves the excluded upstream layers.

**Success-path audit on the live run (g-115-4466, rb-6343, guard-2329).** Budget
the live run as a SUCCESS-PATH audit, not a smoke test that the thing runs. For
every write the tool performs, read the record back from the store and DIFF the
stored fields against what was supplied; for every non-zero exit, read the
script's own contract before calling it a failure. A fixture supplies its own
expectation, so a call that SUCCEEDS while quietly storing something other than
what you passed matches that expectation exactly — which is why this class is
structurally unreachable by fixtures. Measured g-115-4466 (2026-08-01): one
3-item live run found three defects, ALL on the success path (a silently-rewritten
`origin_signal`, a read-back keyed on the value that was never stored, and an
rc=3 that means success).

**Judge the exemption per subcommand (g-115-3475, rb-5355).** A companion script
is a BUNDLE of subcommands with heterogeneous risk, so one whole-artifact verdict
launders the riskiest member through the average — and the riskiest member is
exactly the one carrying the harness's safety claim. Measured while forging
`launch-env-server-session`: 4 of 8 subcommands were exempted as thin wrappers,
and TWO were ineligible — `verify-terminated` returns exit 1 plus a STILL-BILLING
action on a non-terminated instance (a pass/fail verifier), and `teardown` is
state-mutating; both shipped unvalidated. Walk the subcommand list and write one
verdict per entry. (guard-1220, rb-4004, rb-4124.)

## Step 4 registration — why the gates

**Phantom registration (rb-10227, guard-2242, guard-7539).** Measured on a
downstream clone 2026-09-05 11:55Z: `mkdir -p` succeeded, the `Write` of SKILL.md
was refused by the L1 hook, and registration proceeded anyway — registry row
written, skill dir EMPTY, a test goal filed to exercise a skill with no body, two
"forge-skill,complete" board posts, and the model declared SUCCESS. A row
pointing at an absent body is a PHANTOM registration: it advertises a trigger
fleet-wide that dispatches to nothing (guard-2242: a pointer field is not evidence
until its referent is confirmed to exist). The body gate checks DISK PRESENCE at
the load path, deliberately not catalog listing: a script cannot read the model's
catalog. guard-2335 held that a skill forged mid-session could not appear in its
own session's catalog at all. guard-7539 (2026-09-29) superseded it, because Claude
Code 2.1.283 announces such a skill about 45 s after the write. That announcement
reaches only the model, so a catalog assertion is still ungateable.

**`amended_at` is LWW tier 0 (guard-1153).** `merge_forged_skills` resolves a
same-name conflict WHOLE-RECORD, and an amendment bumps no `forged_date` and adds
no FIELD, so without the stamp it falls to a `_canon` lexicographic tiebreak and
can lose DETERMINISTICALLY to an untouched peer copy — every write path reporting
success while nothing lands. Measured 2026-07-28 (g-115-3506 → g-115-3638):
a 4-trigger addition lost 10-to-6 via the Edit tool, a plain python write, AND
`OwnCloudBackend.write_text`, and was byte-identical with the merge arguments
swapped, so retrying could never win. `amended_at` is tier 0 of
`_merge_forged_skill` (LWW on a timestamp written BY THE SAME MUTATION that
writes the field). Two rows were lost this way while `mirror-health.sh` read `healthy`
throughout.

**Git-distribution of forged bodies (g-115-2373, 2026-07-16).** The registry
syncs fleet-wide through the governed store and advertises triggers on every box,
but `.claude/` is NOT an own-cloud governed root — a gitignored body existed ONLY
on its birth box, so trigger resolution dispatched to un-invokable skills on 4/5
boxes (found by g-115-2358 validation). `git add .claude/skills/{name}/` lets the
iteration close-commit sweep it to origin; every fleet box picks it up on its next
`iteration-push` pull. Both ignore forms are retired (the g-115-2272
parallel-forge collision was the shared root-`.gitignore` FILE; disjoint new skill
DIRS cannot conflict). Promotion-seed purity is unaffected: `_seed_engine.py`
auto-derives seed exclusions from the registry (g-306-88), so a committed forged
body still never leaks into the domain-free seed.

## Why extension-before-forge is a gate, not a suggestion

A forge is not free and its cost is permanent: Claude Code loads every skill's
name + description into the system prompt at startup, so each new SKILL.md is
standing per-turn weight on every agent forever, while extension costs zero. The
corpus is a pure additive ratchet — forging adds, nothing subtracts — and
`max_skills` is ratchet-down-only by construction (`modifiable.max_skills` is
`{min: 10, max: 100, default: 100}`, so the modifiable maximum equals the default
and the cap cannot be raised). Measured 2026-08-11: 116 skill dirs against a cap
of 100, and 16 of 130 gaps had already been resolved as
`satisfied-by-extension` — the practice was established and load-bearing while the
skill file mentioned it zero times, so the cheaper path existed and was invisible
at exactly the moment it was needed. Enforced-by-visibility only: `/verify-learning`
check `skill-corpus-count-under-cap` counts the directories, and nothing refuses a
forge.

Why the gap record is re-read and not a goal's paraphrase: gap-074 carried an "evaluate
satisfied-by-extension first" instruction that the forge GOAL's description had dropped —
executing from the goal text alone would have forged a skill the gap record said not to.

## Why the overlap check is by-hand (guard-4841, guard-2119)

Do NOT reach for `skill-relations.sh read --similar {candidate_name}` in the
overlap check: it returns `[]` for EVERY input, including names that certainly
exist (measured 2026-08-22: `uncrossed-seams` → `[]`, `reflect` → `[]`), so its
empty answer is ZERO signal, not evidence of no overlap — and the Constraints
bullet was the one place it was prescribed, which is the one place that empty
answer is most load-bearing. Even a working name-matcher would not suffice: two
skills covering overlapping procedures routinely share no name tokens
(guard-2119). Instead grep the skills corpus for the PROCEDURE'S OWN vocabulary
(the distinctive nouns in the gap's step list) across `.claude/skills/` and
`core/scripts/`, grep `forged_from` across `.claude/skills/*/SKILL.md`, and read
the front matter of the nearest neighbours before concluding the capability is
absent. If a similar skill exists, strengthen it or register a `compose_with`
relation instead of forging a new one.

## Background: how skills are discovered, and prior art

At startup the harness loads each skill's `name`+`description` into the system prompt — ALL
Claude knows until it fires — so the description is the ONLY signal that decides whether a
skill fires; a vague one silently undertriggers.

Anthropic publishes a generic skill-authoring skill at
`anthropics/skills/skills/skill-creator/SKILL.md`
(https://github.com/anthropics/skills/blob/main/skills/skill-creator/SKILL.md)
and a normative best-practices doc at
https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices.

`/forge-skill` layers THIS agent's domain on top of that generic reference:

- Gap detection via `meta/skill-gaps.yaml` (encounter counts, value estimates)
- Curriculum and developmental gates (CALIBRATE+ / EXPLOIT+ thresholds)
- Companion-script generation for restricted operations (SSH, API scopes)
- Registration in `world/forged-skills.yaml` + git-commit of the skill body (fleet distribution)
- Message-board announcement and aspirations-loop validation goal

## Why the body gate runs twice

Step 4 gates the registry write; the run before reporting gates the CLAIM OF COMPLETION, and
they are not the same moment. The coach incident ended with a model announcing success over an
empty skill directory, so "I registered it" and "a body exists" must be established separately.

## Why a follow-up successor is filed only for real work

A placeholder "Validate forged skill" goal that only asks for 3 invocations is noise: the owner
closed 14 of them as noise on 2026-10-27, and the 10 still live all stayed uncompleted.

## Cross-references

- rb-4004, rb-4124, rb-5355, rb-6343 — Step 3.6 dogfood incident traces
- rb-10227 — phantom-registration incident (downstream clone, 2026-09-05)
- guard-1153 — `amended_at` LWW; guard-1195 — capability_level/confidence coupling
- guard-1220, guard-1462, guard-1793, guard-920, guard-2329 — dogfood vacuity/seam guards
- guard-2242, guard-7539 (supersedes guard-2335) — pointer-not-evidence, mid-session catalog listing
- guard-4841, guard-2119 — overlap-check by-hand
- g-115-3131, g-250-269 — typeless default + confidence-gloss correction
- g-115-2373 — forged-body git-distribution
- `.claude/skills/forge-skill/SKILL.md` — the consumer of this rationale
- `.claude/rules/rationale-extraction.md` — the extraction convention this follows
