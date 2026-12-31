# Rationale — fresh-eyes-review signal history

Moved word for word from `.claude/skills/fresh-eyes-review/SKILL.md` (Phases 2 and 5.6) on 2026-12-18 (LLM-reduction item 92), so the incidents and history behind steps 2.2b, 2.3, 2.3b and 2.6b and the Phase 5.6 board-id lesson are read when those steps change, not on every review. The skill keeps each imperative and points here. The Phase 5.6 receipt and all-channel paragraphs and the skill's two reference sections (Relationship to Existing Mechanisms, Restricted Operations) followed on 2026-12-22 (LLM-reduction item 462); the skill keeps their instructions in shorter form. The same section of fresh-eyes-program and of fresh-eyes-tree followed on 2026-12-27 (LLM-reduction item 573), each behind a pointer line in that skill's Chaining list.

## 2.2b — canonical incident (bravo, 2026-07-25)

```text
# Canonical incident (bravo, 2026-07-25): the briefing measured 109 asp-115 vs
# 16 asp-335 closes in 7d against the PM-First Gate alone and concluded
# "sanctioned, not drift". strategic_focus.primary said verbatim "Product goals
# outrank routine infra sweeps at selection time until asp-335 drains"
# (asp-335 was 194/233 — not drained) and its rationale said "spread the work
# across the fleet — some agents idle while others are overloaded", which is a
# verbatim description of what a partner belief had ALREADY reported about this
# agent. The wrong verdict was caught only by an unrelated duplication-gate
# refusal and had to be corrected mid-review. Enforced by guard-1428.
```

## 2.2b — Rule 16 substitution population (moved from the skill)

Moved word for word from the skill's step 2.2b on 2026-12-22 (LLM-reduction item 470). The skill keeps the call, the two splits, the bare-call note and the duty to name the population.

```text
  → RULE 16 SUBSTITUTION POPULATION (g-115-4865): when the parent's Decision
    Rule 16 (guard-2424) substitution measurement runs — scoring what REPLACED
    a drained or fallen lane against Self's PRIMARY mandate — compute it
    through `world/scripts/directive-lane-share.py` and report BOTH splits it
    prints: the aspiration-id split AND the work_class split (the "by
    work_class" table). **The BARE call prints both — `--lane` and
    `--work-class` do NOT select a split.** They are value-taking
    CONFIGURATION flags (`--lane <comma-ids>`, `--work-class <kind>`, default
    `product`); a bare `--lane` exits 2 with "expected one argument". This
    line named them in backticks beside each split until 2026-08-15, which
    reads as the invocation for that split and cost N=53 a turn — the same
    correct-comment-beside-a-copyable-wrong-line shape `/felt-sense-checkin`
    Phase 8 fixed in its own `journal-add.sh` call line on 2026-08-11. An
    aspiration id is a FILING LOCATION, not a work kind: measured at alpha
    N=33 (48h window, n=38 one-off batch-filtered), the on-mandate share read
    7.9% by aspiration id and 36.8% by work_class — a 28.9pp gap, one-signed
    toward INDICTING the agent, because server/backend product work filed
    under asp-115 is invisible as product work to the aspiration-id split
    (checked by title, not inferred: 9 of the 11 asp-115 product-classified
    closes were exactly the Self-mandate lane). STATE EXPLICITLY which
    population the verdict is scored over; a verdict that names no population
    inherits the condemning default, and the series shards are scored by
    aspiration id up to alpha N=71 (see the shard head note).
```

## 2.3 — the retired pending-questions filter

```text
# ⚠ THE OLD FILTER HERE WAS STRUCTURALLY DEAD, FLEET-WIDE, ON EVERY PASS — it read
# "id starts with 'sq-012' OR tags include 'self_evolution'", and measured across all
# five agents (99 records) NEITHER disjunct can ever match: no `tags` key exists in the
# store and zero ids begin with `sq-`. The zero read as "no signal" rather than "this
# step queries a retired surface". ROOT CAUSE is a RETIRED PROTOCOL, not a schema
# mismatch: sq-012's pending-questions PRE-APPROVAL gate was SUPERSEDED 2026-04-22
# (.claude/rules/self.md, guard-380 — "ask first" traded for "notify after, revert if
# wrong"); the signal moved to the board and to journal/self.md revisions, and this step
# was never updated.
# WHY IT SURVIVED ~15 MONTHS: rb-1279 fixed the SYMPTOM by adding 2.3b's board
# channel as a second source, which made the total non-zero and removed all pressure
# to ask why the FIRST source was still zero — a compensating second source masks a
# broken first one indefinitely. Shape: guard-1922 (a signal that is not durably
# readable retires itself silently, always as a pass); reading duty: guard-1419.
```

## 2.3b — incident and the --unread-only history

```text
# ALSO a self-evolution signal that Phase 2.3 above never read. Incident
# (2026-05-24): a no_change verdict landed with self_evolution_signals_count=0
# while alpha self-drift finding msg-20260523-091626-alpha-1586 sat unread on
# the findings board (later actioned by hand as g-115-1213). See rb-1279.
# --unread-only (g-115-2486): count only UNACTIONED signals. A signal ACTIONED
# via `board.py mark-read` (consumed into concrete work, or explicitly retired
# with a resolution note) drops out of the count so it stops re-counting as
# net-divergent residue every review within the 30d window (the stale-signal
# treadmill g-115-2486 fixed: echo ARC-frontier 06-27 + retired-charlie sq-012
# 07-04 re-counted every fresh-eyes review until marked read). Aligned with the
# g-115-1214 intent — an unread finding IS exactly an unactioned one, so
# genuinely-pending signals are still caught (line below already documented "the
# unread finding(s)"); this only aligns the board-read call with that intent.
```

## 2.3 measured case — a consumed signal that decided a verdict

```text
Measured 2026-09-01 (echo, N=121):
    `pq-echo-ayoai-public-web-app-scope`, consumed by N=119 (self.md rev 0027), was
    still the ONLY pq_signal — P=1 not 0, and that single stale count DECIDED the
    verdict (evo=5/conf=0.60 → net 2.0000 `act_later`; at P=0, evo=4/conf=0.75 →
    net 1.0 `no_change`). Predicted at N=120, confirmed live at N=121.
```

## 2.4 — the evolution-log fields that never existed

Moved word for word from Phase 2.4 on 2026-12-22 (LLM-reduction item 449), when its reads moved into `fresh-eyes-briefing-reads.sh`.

```text
# The dev STAGE is NOT in evolution-log.jsonl (schema: {date, event, details};
# probed 2026-07-30, bravo). This step once captured current_stage/
# gap_analysis/interestingness_state here — fields it never had — so it read
# null every pass, and null read as "no signal" not "wrong file" (rb-245: verify
# a field exists in one live record before reporting its absence). The same
# ambiguity survives a CORRECT read, so classify it (guard-4759).
```

## 2.6b measured case — qualifiers at the end of partner beliefs

```text
    Measured 2026-08-06 (alpha N=44, `uname -r`
    6.8.0-136-generic) over all four beliefs held about this agent — lengths
    281/337/413/467 chars, **every qualifying clause past char 245** (offsets 247,
    265, 305, 325), so a `[:130]` survey slice showed NONE of them. Read whole,
    bravo's belief opens "alpha has moved off the asp-335 product lane" and closes
    "the directive lane being drained fleet-wide **rather than deprioritised by any
    one agent**" — an EXHAUSTION reading (Decision Rule 14), the opposite of the
    drift its head states.
```

## fresh-eyes-program 2.6b — the channel and tag correction

Moved word for word from `.claude/skills/fresh-eyes-program/SKILL.md` Phase 2.6b on 2026-12-25 (LLM-reduction item 503), when the step's two reads and tag filter moved into `fresh-eyes-program-prepass.sh --drift-posts`; the tag list now lives in that script's `DRIFT_TAGS`.

```text
# CHANNEL + TAGS CORRECTED 2026-07-30 (g-001-268). The prior form read
# `--channel findings` filtering tags {program_drift, program-drift,
# self_evolution, self-drift} and returned ZERO across 108 unread findings while
# a portfolio divergence was plainly measurable. Cause was a triple mismatch, not
# an absence of drift:
#   (a) the live writer is self-drift-gate.py, which posts `--channel coordination
#       --tags self-drift-gate` (verified in that script, not inferred) — so the
#       reader had both the wrong CHANNEL and the wrong TAG;
#   (b) the findings board's actual drift vocabulary in use is `program-alignment`
#       (30 posts) — none of the four filtered tags appear at all;
#   (c) Phase 2.6's pending-questions path (above) was retired by guard-380 on
#       2026-04-22, so it can only ever return 0.
# Read BOTH channels and match the tags that are actually written. Adding a tag
# to this filter without confirming a WRITER emits it recreates the same zero.
```

Moved word for word from the same step on 2026-12-26 (LLM-reduction item 563), when its read joined `fresh-eyes-briefing-reads.sh --program`; the step keeps a one-line summary.

```text
# --unread-only (g-115-2490, parity with g-115-2486's fresh-eyes-review fix):
# count only UNACTIONED drift signals. A signal ACTIONED via `board.py mark-read`
# (consumed into concrete work, or retired with a resolution note) drops out so
# it stops re-counting as net-divergent residue every review within the 60d
# window. Orthogonal to the deliberate no-agent-scoping below (SCOPE note):
# --unread-only filters by the REVIEWING agent's read-state, NOT by who the
# signal is about — program-wide drift is still read program-wide, it just stops
# counting once the reviewing agent has actioned (marked-read) it.
```

## Phase 5.6 case — g-115-4405, the board id that existed

```text
g-115-4405 was filed claiming this step invented
`msg-20260801-042738-alpha-611`, "verified 3 ways" as existing on no channel. It
exists: `reasoning.jsonl`, authored by alpha at the exact claimed timestamp. All
three verifications had searched `findings` and `coordination` only, against a
board that carries EIGHT channels. The suffix cited as proof of fabrication
("-611, off-pattern against findings -55xx") is the reasoning-channel counter —
the strongest stated evidence for the accusation was confirmation of
authenticity. A channel-incomplete probe does not return "unknown"; it returns a
confident, specific, wrong "this never existed."
```

## Phase 5.6 — the receipt and all-channel paragraphs as the skill stated them

Moved 2026-12-22 (item 462). The skill now states the same two rules in one paragraph; the case they cite is the section above.

```text
**CITE ONLY A RECEIPT YOU CAPTURED (g-115-4405).** If an observation encoded here
needs a board pointer, post FIRST and cite the id `board-post.sh` printed on
stdout — never one recalled from context. Note this skill's own Phase 8 post is
its LAST tool call, so it cannot be the source of an id cited here; if you have
no captured receipt, cite the goal id or the tree node instead. Both resolve.

**VERIFY A BOARD ID ACROSS ALL CHANNELS — this is the actual lesson, and it cost
a goal to learn.** A probe that searches only some channels returns a confident, wrong "this never
existed" (the g-115-4405 case: core/config/rationale/fresh-eyes-review-signal-history.md
§ Phase 5.6 case).

So before concluding any `msg-…` is fabricated, sweep with
`py -3 core/scripts/board-citation-check.py` (add `--exit-on-hits` for gate use).
It resolves citations in live surfaces against ALL channels — which is the whole
point of it — and classifies non-resolving ones as `dangling` or as a schema
`example`. A citation to a PEER deployment's post will not resolve here and is
EXPECTED (`core/config/conventions/cross-deployment-channel.md`). Dangling
citations are real (30 measured 2026-08-10); this one was not.
```

## Relationship to Existing Mechanisms

Moved 2026-12-22 (item 462) from the skill's section of the same name.

```text
| Mechanism | Scope | Trigger | User-facing? |
|-----------|-------|---------|--------------|
| `sq-012` | Single-outcome self-purpose check | Post-goal | Only for significant changes |
| `aspirations-strategic-scan` S3b | Portfolio category coverage | Autonomous cadence (5 goals / 4h) | No |
| `aspirations-evolve` | Portfolio gap + dev-stage tuning | Autonomous cadence (15 goals / 12h) | No |
| `/priority-review` | Portfolio ranking | User pull | Yes, but pull-only |
| `/fresh-eyes-review` | **Portfolio direction** | **Goal-cadence (25 goals)** | **No — local audit** |

Fresh-eyes is the periodic portfolio-direction self-audit and replaces none of
the above: sq-012 still catches per-goal purpose drift (updating Self per
guard-380), strategic-scan watches category concentration, evolution runs gap
analysis, priority-review stays the user's pull. It produces a local briefing
artifact and board post; the user reviews via git log and tracked signals.
```

## fresh-eyes-program: Relationship to Existing Mechanisms

Moved 2026-12-27 (item 573) from `.claude/skills/fresh-eyes-program/SKILL.md`'s section "Relationship to Existing Mechanisms"; the skill's Chaining list keeps a pointer line.

```text
| Mechanism | Scope | Trigger | User-facing? |
|-----------|-------|---------|--------------|
| `sq-012` | Per-agent single-outcome self-purpose check | Post-goal | Only for material changes |
| `aspirations-strategic-scan` S3b | Portfolio category coverage | Autonomous cadence (5 goals / 4h) | No |
| `aspirations-evolve` | Portfolio gap + dev-stage tuning | Autonomous cadence (15 goals / 12h) | No |
| `/priority-review` | Portfolio ranking | User pull | Yes, but pull-only |
| `/fresh-eyes-review` | **Per-agent Self + portfolio** | **25 goals cadence** | **No — local audit** |
| `/fresh-eyes-program` | **World shared purpose + team alignment** | **100 goals cadence** | **No — local audit** |

Fresh-eyes-program is the periodic self-audit at the world-purpose scope.
It does NOT replace any of the above. sq-012 catches per-goal purpose
drift, fresh-eyes-review catches per-agent Self drift every 25 goals,
strategic-scan watches category concentration autonomously, evolution runs
gap analysis, priority-review is the user's anytime portfolio pull.
Fresh-eyes-program is the less-frequent "step back and examine the shared
purpose" that the per-agent rituals never surface because their scope is
Self, not Program. The user reviews all changes via git log and tracked
signals.
```

## fresh-eyes-tree: Relationship to Existing Mechanisms

Moved 2026-12-27 (item 573) from `.claude/skills/fresh-eyes-tree/SKILL.md`'s section "Relationship to Existing Mechanisms"; the skill's Chaining list keeps a pointer line.

```text
| Mechanism | Scope | Trigger | User-facing? |
|-----------|-------|---------|--------------|
| `/tree maintain` | Per-node structural ops (decompose, distill, etc.) | Autonomous + manual | No |
| `/reflect` Step 7 Tree Health Lint | Per-node staleness + cross-ref + width | Reflection cadence | No |
| `l1-skew-check.py` (S1) | Per-L1 distribution measurement | Aspirations-precheck Phase 0.5g (50 goals) | Board post on skew |
| `/fresh-eyes-tree` | **L1 taxonomy itself — is the cut right?** | **200 goals cadence + user demand** | **No — local audit** |
| `l1-domain-rename.sh` / `l1-domain-add.sh` (S8) | Apply approved L1 changes | User invocation | Direct invocation |

Fresh-eyes-tree is the periodic self-audit at the L1-taxonomy scope. It
does NOT replace any of the above. `/tree maintain` keeps node-level
structure healthy; `/reflect` Step 7 lints individual node health; S1
surfaces quantitative skew evidence; S8 applies approved changes (invoked
by the user manually). This skill is the deliberate, low-frequency "step
back and examine the top-level cuts" that none of the others surface. The
user reviews via git log and tracked signals.
```

## Restricted Operations

Moved 2026-12-22 (item 462) from the skill's section of the same name, which now keeps a short body (verify-learning `forged-restricted-ops` requires the heading in any skill with a `-write.sh` companion). The text below names "Phase 5.6 / Phase 8" for the `team-belief-write.sh` write; the call is in Phase 2.6c, as the skill's Chaining section says, and the skill's short body now names 2.6c.

```text
This skill writes one live datastore: **partner-belief entries in
`world/team-state.yaml`**, exclusively via the `team-belief-write.sh`
companion (Phase 5.6 / Phase 8). The write boundary:

- **Canonical writer is the daemon.** `team-belief-write.sh` composes the
  read + set daemon wrappers around the supersede/cap compute in
  `_team_belief.py`; the skill MUST NOT edit `world/team-state.yaml`
  directly (Write/Edit/echo), which would bypass the shared team-state lock
  and the supersede-not-grow hygiene.
- **Each agent is the sole writer of its OWN belief sublist**
  (`agent_status.<self>.beliefs`). This skill never writes another agent's
  sublist — cross-agent signalling goes through `world/board/` per
  `core/config/conventions/coordination.md`.
- **Supersede, do not grow.** A new belief about a partner replaces the
  prior one for that partner (bounded list); the hygiene lives in
  `_team_belief.py`, not in this skill's pseudocode.

No other datastore is mutated — the briefing artifact and board post are the
skill's only other outputs, each through its own canonical path.
```
