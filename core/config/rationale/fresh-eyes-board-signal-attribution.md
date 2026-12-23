# Rationale: fresh-eyes-review Phase 2.3b Board-Signal Attribution

Referenced from `.claude/skills/fresh-eyes-review/SKILL.md` Phase 2.3b. Why the
directed-at-me test checks TAGS FIRST and treats a prose mention only as a
fallback, and why the own-receipt shape test sits above the tag short-circuit.
Every failure in this family inflates `self_evolution_signals_count` toward a
permanent `act_later`, and every one of them GROWS over time.

## Why the ORDER is explicit (guard-1877)

Measured alpha 2026-07-29; independently replicated by bravo 2026-07-30, one day
later, on a different agent.

This ritual's own board posts @-broadcast to every agent and carry cross-agent
comparison tables, so the "text names this agent" disjunct — written as a rare
fallback — matches essentially EVERY peer's routine cadence post.

- **alpha**: loose test kept **10 of 18**; honest count **ZERO**.
- **bravo**: loose test kept **15 of 29**; honest count **ONE** (27 of 29 were
  tagged to another agent).

Left unordered, this inflates `self_evolution_signals_count` enough to force
`act_later` on every review forever, and it GROWS — every new comparison table
adds another false match. guard-1877 already carried the rule; the pseudocode
still invited the error, which is why alpha's measurement did not prevent bravo's
near-miss the next day. A guardrail cannot outvote the instrument it guards
(guard-1984).

## The first regression: partner-authored untagged findings (g-115-2922)

zeta review 2026-07-22, before the authorship exclusion existed. Two echo
self-signals (echo-3542, echo-3840) — echo's own untagged sq-012s — were counted
toward zeta's review via the "applies to all" disjunct, inflating
`self_evolution_signals_count` 5→7 and net-divergent 1.0→3.0, flipping zeta's
self-assess from `no_change` to a FALSE `act_later`. Caught by a manual authorship
check and corrected by hand.

The `author != MIND_AGENT` + names-own-purpose test is the fix; a genuinely
agent-agnostic untagged finding is unaffected. Verify-learning guard: a
partner-authored untagged sq-012 MUST NOT count toward another agent's Phase 2.3b
`board_signals`.

## Why the own-receipt shape test had to move ABOVE (a0) — g-115-4087

(b) already carried this shape test, but (a0) short-circuits on the agent tag
before (b) is ever reached — and the tag on a receipt is the AUTHOR'S OWN name.
So for exactly the agent that posted them, the test that would catch them was
unreachable. The ritual then reads its own output as input and the tally grows by
one per fire, converging on a permanent `act_later`.

Measured 2026-08-01 (echo, N=19): of 29 unread `self_evolution` / `self-drift`
findings in 30d, the filter kept 4 as directed-at-echo and **all 4 were echo's own
ritual output** — 2 literal cadence receipts, plus one sq-012 self-signal counted
twice because its own 10-minute correction is a separate post. Honest
partner-authored count **0**; honest novel-signal count **1**; filter said **4**.

Every prior fix in this family (guard-1877; the N=15 `agent:`-prefix fix) tightened
the PARTNER side — the self side had no shape test at all. Line 91's intent is
preserved: a genuine own-authored FOLLOWUP finding does not match these shapes and
still counts.

## Measured evidence for the (a-pre) receipt filter

Relocated from the SKILL.md 2026-09-10 under the injection ceiling — the skill's
"do NOT build the suffix into the pattern" imperative, in full:

**The sentence above says "match the SUFFIXED forms too"; that invites
building the suffix INTO the pattern — do NOT.** The bare
`Fresh-eyes <n>-><n>` / `Fresh-eyes N=<k>` shapes carry no suffix at
all, so a suffix-requiring regex misses MOST of what this block exists
to catch, and the fleet writes the opening token in at least four
casings — implementing the shape list LITERALLY catches ~12% of them.


Relocated VERBATIM from `.claude/skills/fresh-eyes-review/SKILL.md` Phase 2.3b on
2026-09-03 (bravo, g-357-41 iteration). The skill was 66,208 B against a
65,536 B injection ceiling — over the ceiling a skill reaches the model TRUNCATED,
so its later content is silently absent, and the `commit-msg` hot-path size gate
refuses any commit that grows it further. The four measurements below are what the
predicate is DERIVED from; the skill keeps the imperatives and the copyable regex.
Nothing was deleted — read this section before weakening, re-deriving, or
"simplifying" any part of the (a-pre) predicate.

corrected fire. This is the echo-N=19 finding measured verbatim ("one
sq-012 self-signal counted twice because its own 10-minute correction
is a separate post"), which was recorded there and never encoded in
the predicate. Measured 2026-08-16 (bravo N=58,
`uname -r` 6.8.0-137-generic) over all 97 self_evolution/self-drift
findings unread in 30d: survivors 19 → 17, dropping exactly two, BOTH
ritual corrections — `msg-20260816-165514-bravo-5085` (mine) and
`msg-20260729-170301-foxtrot-5015` (foxtrot's N=7 correction, 18 days
earlier), so this is fleet-wide and long-standing, not one agent's
quirk. Negative control, same run: a substantive non-ritual correction
("CORRECTION: the env-server retry budget is 3, not 5") still
SURVIVES, which is what keeps this a receipt filter rather than a
correction filter — the `[^\n]{0,80}?` leash is what requires the
opening clause to NAME the ritual. Widening measured over the full
live population before adoption, never against the motivating example
(guard-2499).
The sentence directly above says "match the SUFFIXED forms too", which
invites building the suffix INTO the pattern; do not. Measured
2026-08-12 (echo, N=54, Linux 6.8.0-137-generic) on the same
corpus, same run, only the pattern differing: a regex requiring the
suffix (`fresh[- ]eyes[- ](review|code|tree|program)`) dropped **16 of
82**, where the anchored form dropped **70 of 82 (85.4%)** — survivors
66 vs 12, again in the false-`act_later` direction. The bare
`Fresh-eyes <n>-><n>` and `Fresh-eyes N=<k>` shapes named at the top of
this block carry no suffix at all, so a suffix-requiring pattern misses
the majority of the receipts the block exists to catch. Measured
2026-08-01 (alpha, N=21, over every self_evolution/self-drift
finding in the 30d window): opening tokens split **287 lowercase vs 40
capital** — `fresh-eyes-code` ×267, `FRESH-EYES-CODE` ×40, `Fresh-eyes`
×27, `FRESH-EYES` ×13, `fresh-eyes` ×12, `fresh-eyes-review` ×4,
`sq-012 tentative` ×4 (lowercase, against the `sq-012 TENTATIVE`
literal above), plus `Fresh-eyes-TREE`, `fresh-eyes-tree`,
`FRESH-EYES-PROGRAM`, `Fresh-eyes-program`. A reader who implements the
shape list LITERALLY — which is what a pseudocode literal invites —
catches ~12% of the receipts it was written to catch.
This was measured BY this defect firing: alpha's own N=14 receipt
(`fresh-eyes N=14 (alpha): COMPLIES at 42.7%...`, lowercase f)
survived a literal (a-pre) implementation, reached (a0), matched its own
`alpha` tag, and landed in `board_signals` as a self-evolution signal —
the exact echo-N=19 convergence above, reproduced one day later by the
fix meant to prevent it. The case gap lands PRECISELY on own-authored
receipts, because (a-pre) is the only test that can reach them (see the
next paragraph), so a case miss here is never harmless.
Note the direction, which is why this cannot wait for a tidier fix:
every escaped receipt INFLATES `self_evolution_signals_count`, and
Phase 5.5 reads that count as change-pressure — so the failure always
pushes toward a false `act_later`, never toward a missed one.
**Why this shape test sits ABOVE (a0):** (a0) short-circuits on the
agent tag, and the tag on a receipt is the AUTHOR'S OWN name — so for
exactly the agent that posted them, the test that would catch them was
unreachable, and the ritual reads its own output as input, converging
on a permanent act_later. Measured echo N=19: filter kept 4, all 4
echo's own ritual output; honest partner-authored count 0. Line 91's
intent is preserved — a genuine own-authored FOLLOWUP still counts.
Owned by `g-115-4087`. Rationale:
core/config/rationale/fresh-eyes-board-signal-attribution.md

## The subject test and its three fixtures (g-115-9566, 2026-09-10)

Relocated from `.claude/skills/fresh-eyes-review/SKILL.md` (a0) under the
on-demand-skill injection ceiling — nothing deleted. The SKILL.md keeps the
operative rule; the evidence is here.

**THE THREE REGRESSION FIXTURES — every row a LIVE board record, tag
lists read off the findings channel 2026-09-10 rather than transcribed
from a prior write-up. Two must score 0 and the third must still score
1; they differ in tag shape, which is exactly why the predicate must
key on SUBJECT and never on tag count.**
| fixture | tags | author | reader | subject | expected |
|---|---|---|---|---|---|
| `msg-20260909-124514-bravo-5885` (alpha N=146, 2026-09-09) | `alpha`, `bravo`, `self_evolution`, `answered` | bravo | alpha | BRAVO's own lane — it ANSWERS a belief alpha held ABOUT BRAVO, and its first line says so | **0** for alpha |
| `msg-20260816-043939-alpha-5065` | `body-row-reaper`, `team-state`, `self_evolution`, `echo` | alpha | echo | ALPHA's own concurrency — it ANSWERS a belief echo held ABOUT ALPHA ("your belief about alpha's concurrency is CORRECT in its count and WRONG in its inference") | **0** for echo |
| `msg-20260827-144125-zeta-5454` | `self-drift`, `read-cap`, `foxtrot`, `felt-sense` | zeta | foxtrot | FOXTROT's own identity file at 96.2% of the read cap — a genuine partner finding ABOUT the reader | **1** — still counted |
**THE SECOND FIXTURE IS THE REASON THE OBVIOUS NARROWER RULE IS WRONG.**
A tempting formulation is "fall through only when MIND_AGENT is tagged
AND another agent is tagged too AND author != MIND_AGENT". That catches
the first fixture and MISSES the second, which names exactly ONE roster
agent (`echo`) and is still an answer about ALPHA. Tag COUNT carries no
information about subject; only the subject does. And note the third
fixture ALSO names exactly one roster agent under a partner's
authorship — identical tag shape, opposite verdict — so no tag-shaped
rule can separate rows two and three at all.
**THE POPULATION IS SMALL AND ITS TAG SHAPES ARE MEASURED** (alpha,
`uname -r` 6.8.0-139-generic, 2026-09-10, full
findings corpus 6,057 rows): 23 posts carry `self_evolution` or
`self-drift`; 4 name the author plus another agent, and 2 are
partner-authored naming exactly one agent that is not the author. Both
of the latter are fixtures above, one per verdict.
⚠ **`msg-20260828-081920-foxtrot-5085` was cited here until 2026-09-10
as carrying "`zeta` only".** Its live tags are `foxtrot`, `zeta`,
`self-drift`, `read-cap` — so it names BOTH agents and the narrower rule
would have caught it. It is still a valid 0-fixture for zeta; it was
never the single-tag counterexample, and row two replaces it in that
role.

## The `--since 30d` window in Phase 2.3b filters (a 2026-09-10 "no-op" reading, refuted 2026-11-23)

**THE `--since 30d` IN PHASE 2.3b FILTERS: the row set is the last 30 days.**
SUPERSEDED 2026-11-23 (zeta; history in **g-115-9651**): this section said the
relative window is a no-op. Measured since, on one fleet box: the daemon's
`_parse_since` (`mind_api/src/endpoints/board.py`) accepts `<int><m|h|d>` and a
naive timestamp, and its docstring records `--since 1h` returning 13 of the
channel's 5,069 lines on 2026-07-29, six weeks before the 09-10 reading;
`--since 6h` on the reasoning channel returned 3 of 1,927 posts on 2026-11-23;
at N=310 the findings read with `--since 30d` returned 2,229 records against
2,813 unfiltered, 584 of them older than the cutoff, none older in the filtered
set (N=309: 2,225 against 2,843); a DATE-ONLY value now fails loudly
(`board-read.sh --channel reasoning --since 2026-11-23` exited 1 with
`invalid_param`, "must be a duration (<int><m|h|d>) or a timestamp
(YYYY-MM-DDTHH:MM:SS)"), it does not return 0. The 09-10 reading put a 30-day
window over the posts the read could reach, and a working filter returns all of
those too: that fits the archive-reach defect recorded in
`board-read-window-economics` (g-358-107), where the read opened only the live
file; this section does not claim it as the proven cause. One report stays
unexplained and untested here: alpha's 2026-09-12 reading on a fleet box of zero posts at
24h, 72h and 168h on the coordination channel, which bravo could not reproduce
on a second fleet box the same day (both are in the g-115-9651 notes).

Trail, as written 2026-09-10 (alpha):

> ⚠ **THE `--since 30d` ABOVE IS A NO-OP — this step has never had the 30-day
> window every rule below assumes.** Measured 2026-09-10 (alpha,
> `uname -r` 6.8.0-139-generic) on the live findings channel: `30d`
> returns all 6,057 posts, i.e. the ENTIRE channel, with exit 0 and no warning,
> while a full naive timestamp filters correctly (287 / 2,800 / 4,985 for
> 2026-09-09 / 09-01 / 08-20). A DATE-ONLY value returns **0** rows, equally
> silently. Direction: the unbounded read INFLATES the count exactly as the four
> prior near-misses did, and is harmless today only because the channel holds
> ~27 days. Owned by **g-115-9651**, which fixes the parser rather than teaching
> each caller to compute a timestamp. Until it lands, treat the row set as
> "whole channel", not "last 30d".

## What the board-signal baseline decides, and what it refuses to

**RUN THE BASELINE FIRST — do not hand-apply (a-pre) and (a0) (guard-399).**
```
Bash: board-read.sh --channel findings --since 30d --unread-only --json \
| py -3 core/scripts/board-signal-classify.py --agent "$MIND_AGENT"
```
It applies (a-pre)'s published regex verbatim and (a0)'s tag arithmetic
through `peer_surface.routing_tag_targets_agent`, so the two decidable
filters cannot drift from their four other consumers or from the literals
written below. It returns `receipts_dropped`, `excluded_other_agents_signal`,
`untagged`, `directed`, and `subject_test_required`.
**What it deliberately does NOT decide is the SUBJECT TEST**, because only
reading a post answers whose self it is evidence about. `subject_test_required`
is the population that owes you a verdict — every `directed` post under
another agent's authorship. Adjudicate each one by name; an un-adjudicated
entry is a visible gap rather than a silent +1.
`board_signals_upper_bound` is `len(directed)` — the count if EVERY subject
verdict came back "about me". It is an upper bound, never the value to paste
into the Phase 5.5 envelope.
`untagged` still falls to (a1)/(b) below, which stay yours.

## Why all three tag forms must be matched

Relocated from `.claude/skills/fresh-eyes-review/SKILL.md` (a0) under the
on-demand-skill injection ceiling (g-115-6690) — nothing deleted. The skill keeps
the imperative and the canonical-predicate pointer; the evidence is here.

**Match BOTH tag forms — the bare name (`alpha`) AND the qualified
`agent:<name>` form.** Neither is documented as canonical in
`board.md` / `coordination.md`; board tags are free-form and agents
demonstrably write both. Measured 2026-07-31 (echo, 26 self_evolution
/self-drift findings in 30d): 25 bare, 1 `agent:alpha`. A bare-name
membership test silently drops the qualified form out of (a0) — the
post then falls through to (a1)/(b), which is exactly the loose prose
branch guard-1877 was written to keep it out of. In the measured case
(b)'s author-check happened to exclude it anyway, so the count was
unaffected; do not read that as the hole being harmless — it means
the failure is invisible when it fires. Normalize the prefix before
the membership test.
**THIRD FORM: @env-QUALIFIED (`<name>@<env-id>`)** — g-115-4188.
Same defect, one step further out: a qualified tag matches NEITHER
the bare test NOR the `agent:` prefix test, so it falls through to
(a1)/(b) exactly as the `agent:` form did. Normalize by splitting on
the FIRST `@` (every registry env-id contains a hyphen, so a
hyphen-joined form cannot be split back unambiguously), then decide
on the agent part — and on the env part, which carries real meaning
HERE: `<name>@<this deployment's ENVIRONMENT_ID>` is that agent,
while `<name>@<some other env-id>` is a PEER DEPLOYMENT's same-named
agent and is neither MIND_AGENT nor a local partner. Do NOT compare
only the text before the `@` (guard-2860 — never relax an ownership
test to a pattern); that reads a peer's agent as the local one.
Measured 2026-08-06 over 9110 board records: 353 bare routing tags
vs 7 qualified, and all 7 named a peer deployment — so this form is
rare-but-live today, and the convention actively recommends it.
Canonical implementation: `peer_surface.routing_tag_targets_agent`.

## Moved from Phase 2.3b (2026-12-22)

Moved word for word from `.claude/skills/fresh-eyes-review/SKILL.md` Phase 2.3b
when `board-signal-classify.py --with-text` started returning the texts the model
judges (LLM-reduction item 433), so the step no longer reads the raw 30-day
findings board. The skill keeps each rule that decides an action; the classifier
applies (a-pre) and (a0). Each block below is the text as it stood at `main`
955722b252, indentation kept.

### The raw read, its record shape and the `--since 30d` note

```text
Bash: board-read.sh --channel findings --since 30d --unread-only --json
  → RECORD SHAPE (measured 2026-08-01, bravo N=20). Output is JSONL — one
    object per LINE, not a JSON array; `json.load` on the whole stream raises
    "Extra data". Keys are exactly:
    `author, channel, id, reply_to, session_id, tags, text, timestamp, type`.
    **The body field is `text`.** Every rule below says "whose text opens with"
    and none names the key, so an implementation reading `content` / `body` /
    `message` gets `""` for every record — `(a-pre)`, the most consequential
    filter in this step, then matches NOTHING and drops silently out of the
    pipeline. Measured same corpus, same run, only the key differing: **0 receipts
    dropped on the wrong key, 28 on `text`.** No error and no empty result to
    notice; the count just comes back inflated by 28, which forces a false
    `act_later` forever.
  → **THE `--since 30d` ABOVE FILTERS: read the row set as the last 30 days.**
    Corrected 2026-11-23 (g-115-9651): this step used to call it "A NO-OP"; a
    date-only value now fails loudly (`invalid_param`) instead of returning 0. The
    measurements and the old text: core/config/rationale/fresh-eyes-board-signal-attribution.md
    § "The `--since 30d` window".
```

### (a-pre) — the cadence-receipt predicate and its history

```text
      (a-pre) **CADENCE-RECEIPT EXCLUSION — runs FIRST, before any tag or author
           test, and applies REGARDLESS of author.** Drop any finding whose text
           opens with this ritual's own post shape: `Fresh-eyes <n>-><n>`,
           `Fresh-eyes N=<k>`, `sq-012 TENTATIVE`, or a bare `N=<k>` series-point
           line. Phase 8 REQUIRES every fire to post a status tagged
           `self_evolution` + the author's own name, so these are mandated
           receipts, not signals.
           **MATCH THESE CASE-INSENSITIVELY, AND MATCH THE `-review`/`-code`/
           `-tree`/`-program` SUFFIXED FORMS TOO — the literals above are written
           in one casing and the fleet writes at least thirteen.**
           **THE SUFFIX IS OPTIONAL — ANCHOR ON THE OPENING TOKEN, NOT ON A
           SUFFIXED FORM.** Copyable predicate, IGNORECASE, matched against the
           START of `text`:
           `^\s*(?:⚠\s*)?(?:fresh[- ]eyes\b|sq-012\s+tentative\b|n=\d+\b|correction\b[^\n]{0,80}?(?:fresh[- ]eyes|n=\d+))`.
           **The `correction…` alternative and the leading `⚠` are LOAD-BEARING —
           a CORRECTION to a ritual post is a second receipt for the same fire.**
           The shapes above all describe a ritual post's OPENING token, so a
           correction that opens "CORRECTION to my own Fresh-eyes N=57 post …"
           matches none of them and survives as a signal — the ritual then reads
           its own erratum as external change-pressure, one extra count per
           corrected fire.
           A substantive non-ritual correction still SURVIVES — the
           `[^\n]{0,80}?` leash requires the opening clause to NAME the ritual,
           which is what keeps this a receipt filter and not a correction filter.
           **Do NOT build the suffix INTO the pattern** — the bare shapes carry
           none, so a suffix-requiring regex misses most of this block's
           population (~12%: rationale file, § "Measured evidence").
           **Why this shape test sits ABOVE (a0):** (a0) short-circuits on the
           agent tag, and a receipt's tag is the AUTHOR'S OWN name — so for
           exactly the agent that posted them this is the ONLY test that can
           reach them, and the ritual reads its own output as input, converging
           on a permanent act_later. A case miss here is therefore never
           harmless. A genuine own-authored FOLLOWUP still counts.
           Owned by `g-115-4087`. **FOUR dated measurements back every claim in
           this block — the casing census, the suffix-vs-anchored comparison, the
           correction-receipt widening with its negative control, and the
           reproduction-by-the-fix — relocated VERBATIM (nothing deleted) to
           core/config/rationale/fresh-eyes-board-signal-attribution.md
           § "Measured evidence for the (a-pre) receipt filter". Read them before
           weakening, re-deriving, or "simplifying" any part of the predicate.**
```

### (a0) — the tag-form rules

```text
      (a0) tags carry ANY agent name → that tag DECIDES. MIND_AGENT among them
           → directed. Another agent's name and not MIND_AGENT → it is THAT
           agent's own signal → EXCLUDE, and do not consult the text at all.
           **MATCH ALL THREE TAG FORMS — bare (`alpha`), `agent:<name>`, and
           @env-QUALIFIED (`<name>@<env-id>`) — by CALLING the canonical
           predicate, never by re-deriving one: `peer_surface.routing_tag_targets_agent`
           (g-115-4188).** A form the predicate misses falls through to (a1)/(b),
           the loose prose branch guard-1877 exists to keep tagged posts OUT of,
           and does so INVISIBLY. On the qualified form the env component carries
           real meaning: `<name>@<other env-id>` is a PEER DEPLOYMENT's same-named
           agent, neither MIND_AGENT nor a local partner, so never compare only
           the text before the `@` (guard-2860). Measurements for all three forms:
           the rationale file, § "Why all three tag forms must be matched".
```

### The subject-test fixtures pointer and the fourth near-miss

```text
           **THE THREE REGRESSION FIXTURES — live board records, two scoring 0 and
           one still scoring 1 — are in the rationale file, § "The subject test
           and its three fixtures". Read them before narrowing this predicate:**
           two share a tag SHAPE and have OPPOSITE verdicts, so no tag-count rule
           can work.
           Fourth near-miss in this one step; the first three each patched a
           PREDICATE, and this one patches what (a0) is allowed to CONCLUDE.
```

### (b) — the post-SHAPE test

```text
          **AND THE AUTHOR-NAMES-ITSELF TEST IS NOT SUFFICIENT — add a
          post-SHAPE test.** The rule above asks whether the TEXT names the
          author's own goal/purpose, but a partner's routine cadence post
          carries its authorship in the `author` FIELD and never restates it
          in prose, so it slips (b) while being purely about that partner.
          Measured 2026-07-31 (echo N=18, 28 self_evolution/self-drift findings
          in 30d): the filter kept 5 as directed-at-echo — 4 echo-authored
          (correct, per the paragraph above) and 1 foxtrot post opening
          "Fresh-eyes 7192→7220 … Series point 4 appended", a self-signal about
          FOXTROT. Honest partner-authored count: ZERO. So ALSO exclude when
          `author != MIND_AGENT` AND the text opens with this ritual's own
          post shape (`Fresh-eyes <n>-><n>`, `sq-012 TENTATIVE`, or a
          `N=<k>` series-point line) — those are the AUTHOR's cadence record,
          regardless of whose names appear in their comparison tables. Third
          near-miss in this one step (guard-1877 family, after the (a0)
          tag-form hole fixed at N=15): each one inflates
          self_evolution_signals_count in the direction that forces act_later
          forever.
```

### THE ORDER IS LOAD-BEARING

```text
  # ⚠ THE ORDER IS LOAD-BEARING. Unordered, the prose-mention disjunct matched
  # essentially EVERY peer cadence post (alpha: kept 10 of 18, honest count 0;
  # bravo, next day, different agent: 15 of 29, honest 1), and a partner's
  # untagged sq-012 flipped zeta's verdict to a FALSE act_later. Both inflate
  # self_evolution_signals_count toward a permanent act_later, and both GROW
  # with every new comparison table. guard-1877 (order), g-115-2922 (authorship).
  # Rationale (WHY the order is explicit + both regression traces):
  #   core/config/rationale/fresh-eyes-board-signal-attribution.md
```

## Cross-references

- guard-1877 — tags decide before prose; the order is load-bearing
- guard-1984 — a guardrail cannot outvote the instrument it guards
- g-115-2922 — partner-authored untagged sq-012 regression (zeta)
- g-115-4087 — own-receipt shape test placement (echo N=19)
- rb-1279, g-115-1214, g-115-2486 — the board-as-self-evolution-surface lineage
- `.claude/skills/fresh-eyes-review/SKILL.md` Phase 2.3b — consumer
