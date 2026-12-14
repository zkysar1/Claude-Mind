# Rationale: Why a worker reads `outcome_note` at CLAIM, from the record it already holds

Referenced from `.claude/skills/worker-loop/SKILL.md` Phase 2.9. Explains why the
worker path needs its own outcome_note read, why it is a READ of the claim
response rather than a new call, and why the reducer's instrument cannot serve it.

## Why the reducer's instrument does not reach here

The outcome_note instrument lives in `aspirations-select` Phase 2.9. The worker
loop routes through neither `aspirations-select` nor `aspirations-execute` Phase
2 — its Phase 1 calls `goal-selector.sh` and its Phase 2 calls
`aspirations-claim.sh` directly. So the instrument is not weakly wired on this
path; it is **structurally absent** from it.

Measured 2026-08-18 (and independently reconfirmed on a fleet box while
implementing this): `outcome_note` appeared 7 times in worker-loop/SKILL.md and
every occurrence was at line 809 or later — Phase 3.7's stranding note, Phase
3.9's closure evidence, Phase 4a's `do_verify`. All write-side. Phases 1 and 2
named the field zero times.

The consequence is an ordering inversion: **the loop's only prompt to touch that
field is the one that WRITES it**, so the read happens after the work it would
have prevented.

## The concrete cost, observed rather than hypothesised

A worker claimed `g-115-6468`, whose record carried an 11,454-char outcome_note
written by the *same SID* a day earlier. It re-measured all five verification
criteria from scratch and drafted a ~7KB narrative, then discovered the existing
note only when `closure-evidence-write.sh` REFUSED TO CLOBBER IT at Phase 3.9.

Two more instances the same day: `g-335-1291` (a fix built to completion while
the identical fix sat merged on `origin/main`) and `g-364-17` (PR #210 built
while PR #209 shipped and merged four minutes into the build).

None of these is a discipline failure. The read the discipline prescribes was
not wired into the path most work takes.

## Why this is the majority population, not an edge case

Workers execute most units now — 7 worker SIDs against 1 reducer on alpha
(2026-08-16). So the population this instrument cannot see is the **majority** of
claims, which also qualifies any effect size `g-115-6129` measures for the
reducer-side instrument: that measurement is over reducer claims only.

## Why a READ of the held record, and not a new call

`aspirations-claim.sh` already returns the full goal record on success — verified
by observing its own stdout at claim time. So the cheapest correct fix is to read
the object the phase is **already holding**, not to add a lookup.

This matters beyond cost. A new call would be a second retrieval of state the
loop just fetched, and the framework's repeated lesson here is the opposite one:
*read the whole record you are handed, not the one field you have a habit of
checking* (self.md's fifth shipped-read). Adding a call would also give the step
its own failure mode — a lookup that can time out, 404, or race with the claim —
where a field read on an in-hand object has none.

It is also why the step cannot be a `--check-note` flag on the claim script:
the information is already in the response, so a flag would only re-present it.

## Scope boundary against the sibling goals

- `g-115-6129` — asks whether naming outcome_note in `aspirations-select` Phase
  2.9 lowers the re-derivation rate, i.e. whether the instrument WORKS where it
  already is. This is about its POPULATION excluding workers.
- `g-115-6663` — the PUSH-boundary half: work that lands *mid-build*.
- This (`g-115-6695`) — the CLAIM-boundary half: work that already landed
  *before* the claim.

Complementary, not overlapping. A fix to any one of the three leaves the other
two intact.

## Why the imperative is short and lives in the hot path anyway

`.claude/skills/worker-loop/SKILL.md` is a hot-path budgeted member
(`core/config/hot-path-budget.yaml`): every byte is paid on every compaction
cycle of every agent. The convention's prescribed shape is to keep the
imperative there and route the reasoning to an on-demand home — which is this
file. A reader who needs only "what do I do" never loads this; a reader asking
"why does Phase 2.9 exist" gets the whole story.

## The second unread field: `release_negatives` (g-115-8163)

Phase 2.9's enumeration named four narrative fields — `outcome_note`,
`outcome_notes`, `progress_note`, `description`. It did not name
`release_negatives`, and that omission has the same shape as the one this whole
file exists to document, one field over.

`release_negatives` is written by `release()` in
`mind_api/src/endpoints/aspirations_write.py` straight onto the goal record
(`goal["release_negatives"] = negatives[-20:]`), so a claim response carries it
whenever the goal was previously released. It is the TYPED record of why the
last Body let go:

| field | meaning |
|---|---|
| `kind` | `locus` (host/checkout barrier — another box CAN run it) · `capability` (credential barrier — another box probably cannot) · `role` (a worker holding reducer-only work) · `not-due` (a recurring goal that was not actually due) · `progress` (partial advance, nothing blocking) · `other` |
| `reason` | prose; deliberately NOT classified back into `kind` (an over-matching locus regex measured 62.5% false positives over 52 live rows, 2026-09-02) |
| `by` / `box` / `at` | releasing agent, hostname, timestamp |

Absence is not a member of the vocabulary: rows written before the field existed
carry no `kind`, so a consumer reads absent as UNMEASURED, never as a barrier.

**It had zero readers.** `core/scripts/_goal_fields.py` annotates it `# 0`, and
that count was accurate — nothing in `.claude/skills/` named it. A releasing
Body was writing a typed explanation that the next claimant structurally could
not see.

Measured cost (`g-326-256`, 2026-09-05): an alpha worker Body recorded outcome
O4 as MET at 20:16:48 and released; the SAME agent on the SAME box claimed the
goal at 21:14:19 and re-derived the identical conclusion. Fifty-eight minutes.
The releasing Body's own note was on the record the whole time. It was noticed
only because `aspirations-update-goal` happened to echo the full record back
when the defer was written — by accident, not by protocol.

`kind: not-due` deserves specific mention because it is cheap to act on and
expensive to ignore: it says a recurring goal was picked before its cadence
elapsed. A claimant that reads it can check `lastAchievedAt` against
`interval_hours` and release in seconds instead of re-running the work.

### Why the fix is also a warning about enumerations

The relayed lesson was not "add one field". It was that **an enumerated
read-list reads as COMPLETE, so the field it omits is never looked for**. Phase
2.9 exists precisely to stop a claiming Body repeating finished work, and its
own enumeration is what defeated it — a list is a snapshot of which fields
existed when someone wrote it, and it goes stale silently because a missing
field produces no error and no gap in the output, just a confident reader. This
is the same class as `guard-3512`, which added `outcome_notes` to that very list
after the singular form missed prior work — the second time this list has been
patched for omitting a field rather than for being wrong.

The durable remedy is to enumerate from the RECORD rather than from prose: print
every key whose value is a non-trivial string/list/dict and read those, so a
field added later is read the first time. `guard-2283` states the general form
(a document's claim about its own completeness is an unverified claim).

## The release-history line: surfaced at claim, not scored (g-374-85)

The question (filed from a goal put back ten times): the selector does not use
how often a goal was put back, so should selection penalize it, or should the
claimer be told? Measured 2026-11-11 on one box through the sanctioned reader
(`aspirations-query.sh --goal-status pending` and `in-progress`, each saved then
parsed; schema probe first: `release_negatives` is on 223 of 1,899 open goals,
every one a list of `{agent, at, box, kind, reason}`):

- **Population.** 104 goals (5.5%) carry 3 or more entries (98 pending, 6
  in-progress; 69 HIGH, 29 MEDIUM, 6 LOW; 19 recurring). Entry counts run 1: 82,
  2: 37, 3: 19 up to 20: 16, and 20 is the most the store keeps.
- **Score spread.** 19 of the 104 are in the selector's ranking (726 rows, one
  agent's view): scores min 1.46, median 11.17, max 14.59, against min 1.46,
  median 8.23, max 14.59 for the whole ranking; 16 of the 19 sit above the
  ranking median and three are in the top 10. The other 85 are deferred, blocked
  or routed out, so the ranking already hides most of the population.
- **What the put-backs are.** Over the 954 entries on those 104 goals: progress
  598 (63%), other 148, not-due 141, role 26, locus 22, capability 11, untyped 8.
  `progress` is the dominant kind on 69 of the 104 goals; 77 were put back by one
  agent only; 43 have a put-back from the last 24 hours.
- **Who they are.** HIGH priority is 205 of the 1,899 open goals (10.8%) and 69 of
  the 104 (66%).

**Decision: surface at claim, do not score.** A penalty keyed on the count would
fall mostly on HIGH goals and on goals released with `progress`, which is work in
installments. The exemplar shows it: `g-373-94` was put back 14 times (progress 8,
capability 2, locus 1, untyped 3) by four agents and completed on 2026-09-26, and
its cause was structural, not effort (`rb-11593`). The selector already reads the
two kinds that name a mismatch between a goal and a Body: `role` and `locus`
entries, inside a window, through `reducer_selection_policy`. It does not read
`not-due`, yet a recurring goal with three such entries (g-370-58) ranks 726 of
726 at 1.46. Selection-time surfacing (a new key on every
candidate row of the scorer) is not built: the claim response already carries the
whole field, every claimer, reducer and worker, passes through the claim banner at
the moment it commits a pass, and a dominant `progress` kind is a reason to claim
again, not to skip.

What was missing was the print. The banner named the note sizes and nothing about
put-backs, on `g-373-94` and on this goal's own claim. It now adds one stderr line:
count (`20+` at the store cap), kind mix, agent and box spread, and the newest
entry by timestamp with its age and a 160-character reason. From 3 entries up a
second line gives the `rb-11593` reading: a high count is a diagnosis, not a
verdict, so name the surface the outcomes are measured on and whether your lane
reaches it. `test_claim_release_history_banner.py` runs the REAL snippet through
bash the way production does, because a stray double quote, dollar sign, backtick
or backslash in that double-quoted `-c` block truncates the code with exit 0 and
no output (`rb-3607`).

Before and after on `g-373-94`, same record and same bash, HEAD script against the
edited one: before, the banner read only `READ THESE BEFORE ANALYSING ...
progress_note 23.7 KB, outcome_note 4.0 KB`; after, it adds `PUT BACK 14 TIME(S)
... progress 8, untyped 3, capability 2, locus 1 | 4 agent(s), 4 box(es). Newest:
...` and the diagnosis line. Not measured: whether claimers act differently on the
line, the same limit the notes banner has.

## The entry brief: a record over 40k chars (g-115-15676)

"Read every field WHOLE" assumed a record fits a Body's window. On 2026-11-23, 98 open
records were over 40k chars, and one Body held a 109,812-char record on a 131k window.
Its harness shows a command output past 30,000 chars as the first 2,000 plus a saved file,
so every pass paid the record again: 2-3 reads of 84-98k per segment, and segments that
compacted after 7, 16 and 31 calls. The largest repeat read was select-walk's own HELD line,
which prescribed `--goal-field id <goal-id> --full` after every compaction.
`guard-7076` names the fix: a cheap entry path, not a rewrite. Over 40k chars, claim-top
and `worker_execute.py entry-brief` print each long field's start and END (append-ordered,
so the END is the current ledger, `guard-2043`), `verification` whole, the newest
`release_negatives`, and every skipped span with the command that prints exactly that span.
At or under 40k nothing changes: the record prints whole.

## The size line counts the verification block (g-353-13715)

The READ-SURFACE line summed description, progress_note and outcome_note against its 62,500-byte
cap, but a claim response also carries the goal's whole `verification` block, and stored waits pile
up in it. `g-370-09` held 19 of them in 39,514 bytes: its claim response ran 78,944 bytes while the
line counted the 39,430 bytes of the three narrative fields, stayed under the cap and said nothing.
The total now includes the compact-JSON byte size of `verification`, the breakdown names it, and
from a quarter of the total up a hint says that stored waits ride every claim and how they are
cleared. `test_claim_verification_size_banner.py` builds a record shaped like that one and pins
that it fires, that the same narrative with a small block does not, and the exact quarter boundary
of the hint.

## Cross-references

- `g-115-6695` — this goal; relayed from `g-115-6468` by a worker Body
- `g-115-6129`, `g-115-6663` — the sibling halves above
- `rb-5669` / `guard-1719` — retrieve against the REMEDY a goal prescribes, not
  only its problem; this goal instructed exactly that in its own text
- `.claude/rules/retrieve-before-deciding.md` #11 — filing a goal that prescribes
  a fix
- `core/config/conventions/hot-path-size-budget.md` — why the imperative is terse
- `g-374-85` — the release-history line above; `guard-6100` (a release row is a
  stop-and-read signal), `rb-11593` (a high release count is a diagnosis),
  `rb-3607` (quote characters inside a double-quoted `-c` block)
- `g-353-13715` — the verification block joins the size line; stored waits are stamped, retired
  and capped (`core/config/conventions/preconditions.md`)
