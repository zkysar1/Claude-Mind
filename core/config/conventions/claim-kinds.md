# Claim Kinds: a small vocabulary for what a claim is, how we know it, and how far it reaches

Phase 4a of the knowledge-model plan, landed by g-395-06. The plan node is
`category-fact-attribute-knowledge-model-plan` (world knowledge tree,
`system/`); read it first. This convention is the vocabulary half of Phase 4:
the tag a claim carries, what evidence that tag obliges, and ten worked
examples from this world's own nodes.

## Why a kind tag exists

A gate can never check that a claim is true. It CAN check that a claim carries
the evidence its kind requires — a measurement with no date and no n is
incomplete in a way a decision without no recorder is not. Before this tag a
claim carried at most one of two states: a source token (sourced) or
`[UNVERIFIED -- model prior]`. That distinguishes WHERE a claim came from. It
does not say what KIND of claim it is, or how far it reaches. "All dogs are
mammals" and "my dog is a mammal" are both sourced and both true, and code
should treat them differently.

The tag records three things, and they are independent. A claim is fully
described only when all three are answerable:

1. **What makes it true** — the world, or our own say-so.
2. **How we know it** — measured, derived, reported, or the model's prior.
3. **How far it reaches** — its scope.

## The three closed vocabularies

Each vocabulary is CLOSED. A tag outside the vocabulary is not a longer version
of a legal tag; it is a wrong one. If a claim does not fit any member, that is
the news — record it that way instead of stretching a member.

### 1. Made true by

| member | meaning | what changes it |
|---|---|---|
| `world` | empirical: the claim is true because the world is that way | the world moving; a newer measurement |
| `stipulation` | true by our own say-so: a definition, a decision, or the convention of a named scheme at a named version | an edit to the defining text, a later decision by someone with authority, or a new version of the scheme |

`world` and `stipulation` are the two ends of one question. A definition and a
measurement can both be verified by reading a file, and a convention and a
measurement can both be looked up — one "basis" field blurs them (the plan
node, § Considered and rejected). Keep the two questions apart.

### 2. Known by

| member | meaning |
|---|---|
| `measured` | read off an instrument this session or a recorded run, with n |
| `derived` | follows from other claims in this record; it is as good as its premises |
| `reported` | told by a source with a locator; only as good as the source and its corroboration |
| `model-prior` | the model's recollection, unverified — the ground-truth rule's `[UNVERIFIED -- model prior]` tag, now named |

### 3. Scope

| member | meaning | what refutes it |
|---|---|---|
| `one-case` | true of this instance only | a corrected reading of the instance |
| `every-case` | true of all instances; ONE counterexample refutes it | a single counterexample |
| `typical-case` | a generic ("ducks lay eggs"): needs a rate and tolerates exceptions | a changed rate, not an exception |
| `at-least-one` | a witness exists; says nothing about the rest | the witness disappearing |

## The seven kind tags

A kind is a named bundle of the three answers above. The bundle is what makes
the tag easy to apply: you pick the kind, and the other two vocabularies are
already decided for you.

| kind tag | made true by | known by | typical scope | what refutes it | evidence it MUST carry |
|---|---|---|---|---|---|
| `definition` | stipulation | — | every-case | nothing empirical; only supersession | pointer to the defining file or record |
| `convention` | stipulation | — | every-case | the scheme's own text | scheme name and version or date |
| `decision` | stipulation | — | one-case | nothing empirical | who decided, when, where recorded |
| `measured` | world | measured | one-case | a newer measurement | instrument (command), date, box, n |
| `derived` | world | derived | varies with premises | a refuted premise or a broken step | the claims it rests on |
| `generalisation` | world | measured | every-case or typical-case | universal: one counterexample; generic: a changed rate | support count, known exceptions, population |
| `reported` | world | reported | varies with the source | a contradicting measurement | locator of the source, fetched in session |

The evidence column is the plan node's core claim, reproduced verbatim: **a
gate cannot check that a claim is true, but it can check that a claim carries
the evidence its kind requires.** The table is the contract a write gate
checks shape against.

## Tag syntax

The tag rides on the two line shapes the Mind already writes claims into. It
never adds a new store (the plan node, § Considered and rejected: Verified
Values, the source-token rule and the confidence ledger already exist).

### On a Verified Values line

A Verified Values bullet or table row carries the kind tag in brackets right
after the claim, before its source token:

```
- [measured] Total the framework git repos: 38 — instrument: git ls-remote over the org listing, 2026-12-15, box <box-id>, n=38 (g-115-6470)
```

For a `generalisation` the support count and its exceptions ride with the tag:

```
- [generalisation|every-case|support=9|exceptions=0] A suppressed goal's declared ratio exceeds 3.0 — measured over the 2026-09-21 formation population on one box, n=13 (g-115-23, recurring-cadence yardstick)
```

### On a source-token line

A line that already carries a source token gains the kind tag beside it. The
source token stays; the tag says what KIND of sourced claim the token backs:

```
- The Phase 1 decision changed what retrieval prints, not how it ranks [decision] — who: alpha; when: 2026-12-14; where: decisions board msg-20261214-225342-alpha-2465
```

### The generalisation qualifier

A `generalisation` is the one kind whose scope is a choice, not a default, so
the tag carries it explicitly: `[generalisation|every-case]` or
`[generalisation|typical-case]`, plus `support=<n>` and `exceptions=<n>` (or
`exceptions=<list>`). A generalisation with no support count is a claim that
has not earned its word.

## The evidence each kind must carry

This is the row a gate checks. Restated as obligations, one per kind:

- **definition** — point at the defining text. "X is defined as …" with no
  pointer is a claim about a definition that nobody can check.
- **convention** — name the scheme AND its version or date. "Per the OKF"
  without a version is not a convention claim; it is a vibe.
- **decision** — who, when, where. A decision with no recorder is an opinion.
- **measured** — instrument, date, box, n. A number with no instrument is a
  rumour with a decimal point.
- **derived** — name the premises. A derivation that names no premises cannot
  be re-checked when one of them moves.
- **generalisation** — support count, known exceptions, population. The three
  together are what separate "every duck lays eggs" from "ducks lay eggs".
- **reported** — the source locator, fetched in session. A locator nobody
  opened this session is decorative (the ground-truth rule's own finding).

## Tie-breaks and stated homes

The g-395-18 agreement study (60-line draw, three readers) measured 76 kind
disagreements on its draw, 37 of them `measured` against `reported`, and found
three shapes the kind table did not answer. Each now has a stated home.

### Measured against reported: does the row SHOW an instrument, or only NAME a source?

A reading copied into a node from another record is `measured` when the row
shows the instrument (the command or script that produced the figure) or the
date of the read; it is `reported` when it only names a source. A goal id, a
script run, a child node or the queue named as provenance does not by itself
make a row `reported`: the tag follows what the row carries, not what it cites.
Worked examples — both from the g-395-18 draw (sample-60.txt, lines 5 and 7),
the two shapes where the analyst tagged `reported` and both cold readers
tagged `measured` (g-395-18 outcome note):

**Tie-break example A (draw line 5)** — `system/system-constraints-loop/goal-lifecycle-mechanics/close-review-yield-2026-09/close-review-yield-2026-11`
    > **Re-read 2026-11-24** (`close-review-queue.py stats`, g-375-20 occurrence 264, zeta, a fleet box,

    `[measured|world|one-case]` — the row shows the instrument
    (`close-review-queue.py stats`), the date (2026-11-24) and the box (genericized;
    the node itself names it).
    The goal id and occurrence number are provenance riding on an instrument
    reading, not a substitute for one.

**Tie-break example B (draw line 7)** — `system/system-constraints-loop/selection-and-scoring/recurring-starvation-is-out-competition/recurring-starvation-remedy-mechanics`
    > **Baseline read 2026-10-05T02:3x, so the opt-in has a stated starting
    > point.** `g-115-10181`: achievedCount 14, lastAchievedAt
    > 2026-10-04T21:30:07, `interval_hours` 48 (original 24). `g-250-107`:
    > achievedCount 26, lastAchievedAt 2026-10-04T23:20:53, `interval_hours`
    > 81.0 (original 54.0). Both `dispatch_lane` `always-run`, pending,
    > unclaimed (source: g-115-10181, g-250-107; each read by id with
    > `aspirations-query.sh --goal-field id <goal> --full`).

    `[measured|world|one-case]` — the row shows the date of the read
    (2026-10-05T02:3x) and the instrument that took it
    (`aspirations-query.sh --goal-field id <goal> --full`, named in the row).
    A reader who tags this `reported` because it cites two goal ids has
    applied cite-not-carry: the figures came from an instrument the row names.

The converse is example 8 above (`reported`): a cause told by a reasoning-bank
entry and a commit sha, with no instrument the row shows. A locator nobody
opened this session is decorative; so is a figure whose instrument the row
does not show.

### IF ... THEN operating rules are `convention` rows

An operating rule — "IF <condition> THEN <action>" — is stipulation, not
world: it is true because someone wrote it down, and a later decision by
someone with authority changes it. It takes the `convention` kind
(`[convention|stipulation|every-case]`) and carries the convention obligation:
the scheme it operates under, named, with its date or id (for a tree rule, the
node, convention or goal that authored it). The g-395-18 draw's five
prescription lines (10, 40, 45, 52, 56) were tagged `convention` by both cold
readers on four of them and by the analyst on none; this section settles the
split — the kind exists, rule rows use it, and its evidence obligation is what
makes a rule checkable rather than ambient.

### Name-lists with no locator are model-prior, not `reported`

A list of names with no source locator — a literature list, a set of
components recalled from training — is not `reported`: `reported` requires a
locator fetched in session, and there is none to fetch. Such a line carries
the ground-truth rule's `[UNVERIFIED -- model prior]` tag (the `model-prior`
member of known-by, § 2), and no kind tag claims it is sourced. The g-395-18
draw's two such lines (39 and 58) were tagged `reported` by all three readers,
one of them calling it "model-prior in substance, placed under reported by
stretching". This section ends the stretch.

## Ten worked examples

Each example is a real claim line from a node of this world, tagged. The node
key is given so a reader can check the tag against the sentence. These are the
calibration set: two agents reading the same line should reach the same tag.

1. **definition** — `system/scanner-design-patterns/granularity-stratified-partial-axis`
   > `retire` is defined as *"decision != noop count == 0 over window."*

   `[definition|stipulation]` — made true by our say-so; the evidence is the
   pointer to the defining text (the module this node reads). No empirical
   refutes it; only supersession does.

2. **definition** — `system/system-constraints-loop/measurement-and-signal-semantics/recurring-cadence-declared-vs-measured-yardstick`
   > a suppressed goal is defined as age above 3 x interval and age at most 3 x basis

   `[definition|stipulation]` — the node itself says the numeric clause is TRUE
   BY CONSTRUCTION. The definition is the whole claim; there is nothing to
   measure.

3. **definition** — `system/system-constraints-loop/measurement-and-signal-semantics/deep-close-findings-capture-rate`
   > the alerts lane is defined as *every key* not under `agent-inbox/`

   `[definition|stipulation]` — a stipulated set predicate; the evidence is the
   pointer to the defining code (`InboxWatchVerticle.summarize()`). Note the
   node's own honesty: the conclusion it corrects was right, but the mechanism
   attached to it ("a cursor") was wrong — a definition pinned to what the code
   actually does is what makes the claim checkable, and a right conclusion under
   a wrong mechanism is worth correcting rather than leaving.

4. **decision** — `system/category-fact-attribute-knowledge-model-plan`
   > The Phase 1 decision changed what retrieval prints, not how it ranks.

   `[decision|stipulation|one-case]` — made true by authority. The evidence it
   carries: who (alpha), when (2026-12-14), where (decisions board
   msg-20261214-225342-alpha-2465). A later decision by someone with authority
   is the only thing that changes it.

5. **measured** — `system/category-fact-attribute-knowledge-model-plan`
   > First census reading: 3039 nodes, 1320 with a level and no confidence.

   `[measured|world|one-case]` — instrument: `knowledge-model-census.sh`;
   date: 2026-12-14T17:28:30Z; box: one box's local mirror; n: 3039 nodes. A
   newer measurement refutes it; the node keeps dated readings beside each
   other rather than merging them, because a measurement is evidence about a
   moment.

6. **derived** — `system/daemon-only-architecture/mind-api-restart-log-reading`
   > Each of the 8 stops from 2026-10-26T14:11:16 to 2026-10-27T17:40:06 came 5
   > to 24 s after such a move in the git reflog.

   `[derived|world|one-case]` — the claim rests on two other claims (the stop
   rows and the reflog moves) plus the matcher that joins them. The evidence it
   carries is those premises; if a premise is refuted the derivation falls with
   it. The node's own control (5 of 7 stops within 30 s, 2 far outside) is what
   makes the derivation checkable rather than decorative.

7. **generalisation** — `system/system-constraints-loop/measurement-and-signal-semantics/recurring-cadence-declared-vs-measured-yardstick`
   > The numeric clause is TRUE BY CONSTRUCTION … every suppressed goal has a
   > declared ratio above 3.0.

   `[generalisation|every-case|support=9|exceptions=0]` — support count 9 (the
   nine goals listed), known exceptions 0, population the 2026-09-21 formation
   set. The node is careful to say it tests the mechanism, not the set — the
   population moved (13 on one box at formation, 9 on another box today), and a
   generalisation must name its population for exactly that reason.

8. **reported** — `system/daemon-only-architecture/mind-api-restart-log-reading`
   > The stall cause was `_evict_if_oversize` in `endpoints/cache_object.py`
   > walking the whole object cache after every miss; the fix is commit
   > fc368a718a.

   `[reported|world|one-case]` — the cause is told by a source (the reasoning
   bank entry rb-100319@ayoai-mind and the fix commit), not re-measured here. The
   evidence it must carry is the locator, fetched in session: rb-100319@ayoai-mind
   and the commit sha. A contradicting measurement is what would refute it, not another
   retelling.

9. **measured** — `system/deploy-state-verification/provision-forensics-after-instance-termination`
   > CloudTrail group: 1,986,964,289 bytes, no retention, created 2026-07-23.

   `[measured|world|one-case]` — instrument: CloudTrail read; date: 2026-10-30;
   box: the forensics box; source token g-357-61. The node's table carries date
   and source per row, which is the shape a `measured` claim must have.

10. **measured** — `system/daemon-only-architecture/owncloud-object-mutability-classification`
    > Class B — rewritten in place; tail reads UNSOUND — 122.67 GB/day = 91.8%
    > of all version bytes (94.5% of classified).

    `[measured|world|one-case]` — instrument: the version-byte classifier over
    the object store; the node states its denominators (94.5% OF CLASSIFIED),
    which is what keeps a measured figure from quietly becoming a
    generalisation. Had the node meant "of all bytes", the scope tag would say
    so.

## How to apply this (and how not to)

- **Start with new writes and the most-retrieved nodes.** No bulk retro-tagging
  (the plan node, Phase 4). A tag retro-fitted in bulk is a tag nobody read.
- **Two agents, same line, same tag.** That is the bar this convention sets.
  If two readers disagree on example 7 above, the convention is wrong, not the
  readers.
- **A tag is not a gate yet.** Phase 4a lands the vocabulary. The write gate
  that checks shape per kind is a later phase; until then the tag is
  load-bearing prose, and the ground-truth rule's advisory gate is the only
  enforcement.
- **Retrieval shows the kind and the age.** Phase 4's exit is the share of new
  load-bearing claims carrying a kind, and sampled agreement between the tagged
  kind and a second reader. This convention is what makes that measurable.

## What this does NOT do

- It does not judge truth. A `measured` tag does not make a figure true; it
  says the figure came from an instrument, and the instrument is checkable.
- It does not add a store. The tag rides on lines that already exist.
- It does not rename categories or normalise labels (guard-7946@ayoai-mind; the plan
  node, § Considered and rejected).

## Cross-references

- Plan and rationale: world knowledge tree node
  `category-fact-attribute-knowledge-model-plan` (asp-395, goals g-395-01..17)
- `.claude/rules/ground-truth-citation.md` — the source-token rule this
  vocabulary extends; its four source tokens (URL, tree node key, board
  `msg-` id, `g-NNN-NN` goal id) are what a `reported` claim's locator must be
- `core/config/conventions/ground-truth-citation.md` — the write-path gate
  mechanism; the kind tag is the shape it will one day check
- `.claude/rules/verify-before-assuming.md` — the sibling for negative claims
- g-395-06 (this convention), g-395-01 (the census ruler), g-357-42/43/44
  (the citation gate family)