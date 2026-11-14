# Rationale: The Pattern-Signature Source of the Commons Lane

Referenced from `core/scripts/commons_lane.py` (`signature_evidence`, the `pattern-signature` branch of
`make_candidate`) and the "Sources" section of `core/config/conventions/commons-contribution.md`. Why a
pattern signature reaches the commons the way it does, and why a resolved hypothesis does not yet.

## Why a pattern signature is a source at all

A reasoning-bank entry says what to do and a guardrail says what to refuse. A pattern signature says
something neither does: when these conditions hold, expect this outcome, and here is how often that was
confirmed. It is the framework's own record of a regularity it measured, which is what a commons wants
and what a world's other agents can use without having lived the failure. The owner's census of what
reaches the commons named signatures among the kinds of learning that reached it not at all.

The lane already had everything a signature needs: a reader script with `--active`, the classifier, the
generalizer, the screen and the ledger. So the source is one more branch of `make_candidate` and one more
row of `READERS`, and the queue stage, the send stage and the status view take it without a change,
because each of them reads the sources through `SOURCES` and remakes a lesson with `make_candidate`.

## Why only a settled signature

A signature nobody has measured is a guess about a pattern, and one that mostly failed is evidence
against its own text. Neither is a lesson. The commons ranks what it holds by the usage and outcome
reports its readers post, and a record it should never have been given costs every reader a look before
that ranking can bury it. So the lane waits until the world's own counters say the pattern held: at least
five recorded cases, and at least three fifths of them confirmed.

The two numbers are shipping defaults and were not measured against a gateway; they are `SIG_MIN_OUTCOMES`
and the last row of `SIG_BANDS`. They are read from the raw counters and never from the stored
`accuracy`, which is a derived field that can lag them. A counter that is not a whole number, a count of
confirmed cases above the count recorded, and a boolean (which Python counts as an integer) all read as
not settled.

A signature that stops being settled keeps its ledger row: the sweep never withdraws a queued lesson
because it was not found, the same rule every other source follows. The send stage remakes each lesson
from the live store before it sends, finds no candidate, and skips the row with a count.

## Why the evidence is words in bands, and why it leads

The content hash covers the approach text, and the commons treats a new hash as a new record. If the
evidence sentence carried the counts, every recorded outcome would change the text and the commons would
fill with near copies of one pattern, differing by one confirmed case. So the evidence is a sentence with
a scale ("5, 10, 20 or 50 or more cases") and a band ("almost every time", "most of the time", "more
often than not"), and a signature mints a new record only when it crosses a scale or a band: a few times
in its life, never once per outcome. Bands are integer fractions, so no float decides which side of a line
a signature falls.

`generalize()` ends the approach at the first step it has to cut. A signature's expected outcome can be
far longer than one step, so a sentence placed after it would be the first thing the cut removed. The
evidence is the first step, short enough never to be cut, and the expected outcome follows as one
paragraph so the description keeps its room.

## Why the outcome word is `unknown`

A signature predicts. It does not report that applying an approach succeeded or failed, so it takes the
word the lane already gives a lesson with no verdict. This is the same kind of shape choice as the open
contracts for guardrails: the first preview against a test world confirms the gateway stores a record
with this word.

## Why the audience comes from the category and the tags, and the date from `created`

A signature carries no `applies_to`, so the classifier has only its category and tags, and a signature
with neither is `domain` and stays home: the default is that a lesson must earn a shareable audience. The
`source` field, which names where a signature came from, is read as the origin, so a signature a person
directed is `domain` for the same reason a directed guardrail is.

Admission follows `created`, as for the other sources. A signature written before the lane started stays
home even if its counters settle afterwards: the pattern was authored before the world agreed to share,
and "what is learned from then on" is read by when the lesson was written. The operator who wants older
ones sets `since`.

## What is not a source yet: resolved hypotheses

A hypothesis is a prediction, and a resolved one records whether the prediction held. The lesson drawn
from it is already written down by the reflection that resolved it, as the reasoning-bank entries and the
signatures this lane reads, so sending the raw record would add mostly the world's own claims to what the
lane already carries. The store also has two shapes (live records and archived ones use different field
names) and the archive is read in full to find them, which no other source costs. A hypothesis source
therefore needs its own design and the owner's decision on whether a raw claim is something the commons
should hold at all. Until then the lane reads three stores and no hypothesis.

## Cross-references

- `core/config/rationale/commons-contribution-lane.md` — why the lane is a sweep, fail-closed, dial-gated
- `core/config/rationale/commons-lane-tick.md` — why the trigger is a tick, with one sender, report first
- `core/config/conventions/pattern-signatures.md` — the store, its schema and its reader
- guard-1664 — the docs name the command that counts a live corpus and never write the count
