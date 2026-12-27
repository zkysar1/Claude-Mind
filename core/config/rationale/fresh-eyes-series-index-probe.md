# Rationale: fresh-eyes-review Phase 2.0 Series-Index (N) Probe

Referenced from `.claude/skills/fresh-eyes-review/SKILL.md` Phase 2.0. Why the
N-allocation probe has three branches, why each filter is case-insensitive and
position-anchored, why it reads the authoritative store rather than the mirror,
and why it must be re-run at WRITE time. Every defect below returns a
wrong-but-well-formed N, which reads as plausible rather than as an error.

Since g-115-10980 (2026-10-03) the probe is `core/scripts/fresh-eyes-series-n.sh`, called from Phase 2.0(a);
it used to be one line of that SKILL.md. Sections below that quote the probe quote the inline form they were
measured on: read "branch 3" as the script's third branch, and read "Why the probe is a script, and why
branch 3 reads a row's OWN index" before relying on any statement here about what branch 3 matches.

## Why there is no fleet-wide "top" or "tail"

Measured twice, 12 days apart, all five shards: `sed '1,140p'` returns one agent's
NEWEST row and another's OLDEST, and both look like a series. One shard is now
NEITHER — an off-by-SEVEN that overwrote six successors' slots — and an ordering
classifier passes VACUOUSLY on the shards with zero `## N=` headings (guard-1922).
Yours may describe only yours (guard-3487). "Read the TOP" and "read the TAIL"
have EACH been wrong for some agent at some date. Dated readings, verbatim:
`world/readings/fresh-eyes-shard-readings.md`.

## Why the forward-reference exclusion must be case-insensitive

It was `-v` until 2026-08-16. Fleet agents write the pre-registration heading in
more than one casing: bravo writes `### HANDOFF to N=k` in caps, which the
case-SENSITIVE `Handoff to N=` filter does not match, so the forward reference
leaks into the MAX and the probe returns the NEXT pass's number. Measured that day
on bravo's shard, same file, same run, only the flag differing: `-v` -> **57**,
`-vi` -> **56**, against a true newest entry of `## N=56`. The failure is silent
and off-by-one in the direction that makes the briefing overwrite its own
successor's slot.

This is the SAME case lesson Phase 2.3b's (a-pre) block measured at length ("MATCH
THESE CASE-INSENSITIVELY... 287 lowercase vs 40 capital") — learned there, never
propagated to this sibling filter in the same file. When you fix a casing
assumption in one filter, grep the file for the others. guard-2653 is about WHAT
to exclude; this is about the MATCH surviving how five different agents actually
type it.

## Why three branches, and why NOT a single union regex

Heading-only was wrong for echo by THREE on 2026-08-17 (returned 15 against a true
71) because echo writes rows as TABLE ROWS (`| **N=68** …`), which no heading grep
can see at any casing.

Do NOT "simplify" this to a single union regex: the obvious form
`^(#{1,4} |\| \*\*)N=[0-9]+` requires `N=` IMMEDIATELY after the prefix and so
returns EMPTY for alpha and zeta, whose headings carry other text first. Measured
that day across all five shards, both forms — the union regressed **2 of 5 to
nothing** while the max-of-both regressed none.

VERIFIED against ground truth 2026-08-18 (zeta, `uname -r`
6.8.0-137-generic), all five shards, old two-branch vs new three-branch, same run:
alpha 83→83 · bravo 61→61 · echo 73→73 · foxtrot 57→57 · **zeta 34→79**. Zero
regressions, zero over-matches, and zeta corrected by **45**.

## Why the third branch takes the FIRST `N=` per row

> **Superseded in part by g-115-10980 (2026-10-03).** "First `N=` per row" assumed a row's own index comes
> first, and four recorded rows broke that. Branch 3 now takes the row's OWN index, the bold `N=k` that opens
> a cell (section below). What this section rejected still stands: a max WITHIN a row is wrong (echo's N=73
> row names N=74), and position, never wording, is the discriminator.

A row's own index appears FIRST (in its date cell or at the head of its verdict
cell); any other `N=` later in the same row is prose referring to a DIFFERENT
point — including a FORWARD one. Measured 2026-08-18 (zeta): a
max-within-row variant read echo as **74** when echo's newest row is **73**,
because echo's own N=73 row names N=74 in its body. guard-2653's `handoff to N=`
filter does not catch that phrasing and cannot be widened to (the forms are
unbounded prose) — position is the reliable discriminator, not wording.

## Why branch 3 is an `awk match()` and NEVER a `^[^N]*` sed prefix (g-115-10215)

Branch 3 read `sed -nE 's/^[^N]*(N=[0-9]+).*/\1/p'` until 2026-09-20. The
`^[^N]*` prefix is the defect: it stops at the FIRST capital N in the row, and
if that N is not followed by `=` the substitution never matches, so `-n` prints
NOTHING and the row is silently skipped. Any row whose prose carries a capital-N
word — NOT, NEW, NOTE, NEVER, UNCHANGED — ahead of its own index is dropped from
the max. The failure rate RISES with how eventful the series is, because those
are exactly the words a lane-definition-change row needs.

MEASURED on the live authoritative zeta shard (echo, `uname
-r` 6.8.0-139-generic, 2026-09-20, 531,824 B via `backend-cat.sh`):
rows containing an index token **93**; the sed form extracted **90** (dropped
N=116 "NEW 4-id lane", N=135 "UNCHANGED from", N=164 "NOT comparable");
the awk form extracts **93 of 93**.

The drop is only VISIBLE when an eaten row holds the max, and then it is a
COLLISION, not a gap. Reproduced by truncating the shard at its 2026-09-17 state
(newest row = N=164): sed composite **163**, awk composite **164**. At 163 the
next pass mints N=164 on top of a live row — and the g-115-8055 write-time
re-probe cannot catch it, because both probes run the same branch, so the value
never "moves" and every drift and integrity check reports `[match]` over a
duplicate index (guard-5322, guard-1876).

The fix keeps first-`N=`-per-row semantics and drops the negated class
entirely, anchoring on the token instead of on what precedes it:
`awk 'match($0, /N=[0-9]+/) { print substr($0, RSTART, RLENGTH) }'`. POSIX
`match()` is leftmost, so it is the same rule the section above requires — and
it is NOT the rejected within-row max: on that same shard the whole-file token
max is **174** (a cross-reference inside the N=160 row's prose) while the awk
form returns **168**, the true newest row. Zero regressions across all five
shards, same run, old vs new composite: alpha 174/174 · bravo 169/169 · echo
159/159 · foxtrot 118/118 · zeta 168/168.

Two adjacent hazards were MEASURED and are not applicable to these shards
today, recorded so the next reader does not re-derive them: CRLF (guard-987) —
0 carriage returns in all five, against a positive control returning 1; and
fenced code blocks (guard-526, the `prose-filter-pattern` node) — 0
triple-backtick lines in all five, against a positive control returning 2. Both
become live the day a shard gains a fence.

## Why the probe is a script, and why branch 3 reads a row's OWN index (g-115-10980)

**The probe was inline in the SKILL.md until 2026-10-03, and a skill body is rewritten with its invocation
arguments before it is read.** Branch 3 was `awk 'match($0, /N=[0-9]+/) ...'`. Invoked as
`/fresh-eyes-review --cadence` (the only automatic path: the precheck always passes it) the injected copy read
`match(--cadence, /N=[0-9]+/)`, which is valid awk (a pre-decrement of an uninitialised variable): exit 0, no
output, no warning (guard-5508). Measured on the five live authoritative shards (alpha worker Body,
`uname -r` 6.8.0-142-generic, 2026-10-03T14:54Z), on-disk form against injected form: alpha 204/204,
bravo 200/200, echo 190/190, foxtrot 139/139, **zeta 202/34**. Only zeta is hurt, because only zeta's index lives
exclusively in table rows (its headings max at 34, a stray prose token); there the injected probe under-reads by
168 and the next pass would mint N=35 on top of a live row, the collision direction every other defect in this
file is about. It was re-met on at least five cadence passes (zeta 2026-09-26 and 2026-10-03, bravo 09-29,
foxtrot 09-30, alpha 10-02). Raw numbers: `audit-reports/g-115-10980/shard-measure.txt` in the world store.

**Why a script and not `$(0)`.** The aspirations-spark fix (g-115-11212) rewrote `$1` as `$(1)`, which the
harness's `\$\d+(?!\w)` does not match. That works, but it leaves a 781-byte line in a file with 19 bytes of
headroom under its injection ceiling (65,517 of 65,536 B), leaves the probe untestable (no test runs a line of
skill prose), and leans on the harness's substitution grammar staying as measured. A script file is never
rewritten; the move also shrank the SKILL.md by 221 bytes.

**Why branch 3 now reads a row's OWN index, not its first `N=`.** The first-`N=` rule assumed a row's own index
comes first. Four recorded rows broke that, in both directions. A backward pointer ahead of the own index returned
the PREVIOUS point, which is a collision (zeta N=183, "carried from N=182"; zeta N=200, "the 7 ids of N=199").
In the field|value layout a value row has no index of its own, so its first `N=` was a forward pointer that
inflated the answer (alpha N=185; alpha N=195, "carry it to N=196", guard-5784). All four were held off only by a
write-side convention (`world/readings/fresh-eyes-shard-readings.md`), which is honour-system. A row's own index is
the bold `N=k` that OPENS a cell (`| **N=k`, leftmost in the row). Measured on the five live shards, the first
bold `N=` token of a row opens its cell in 21 of 21 bravo rows, 46 of 46 echo rows, 126 of 126 zeta rows and 4 of
5 alpha rows; the fifth is the closing `**` of "**Population note:**" followed by " N=201's figures", which is
why a bare `**N=` match is too loose and the anchor is the cell head. Under that rule the script returned the
same N as the old on-disk form on every live shard (204, 200, 190, 139, 202) and read correctly the two zeta rows
whose first `N=` was a backward pointer (N=183 and N=193; their first `N=` were 182 and 192). The g-115-10215
rows (N=116 "NEW", N=135 "UNCHANGED", N=164 "NOT") each carry a cell-head bold own index equal to their first
`N=`, so they are still extracted: the match is on the token, leftmost, with no negated-class prefix.

**The trade this makes, stated plainly.** A row whose own index is NOT bold now contributes nothing, which
under-reads in the collision direction. The live-shard rows that carry an `N=` but no cell-head bold one are not
series points: alpha 24 field rows, bravo 8 archive-index and fold rows, echo 1 carve row, zeta 1 prose row (I
read all of echo's and zeta's and the first six of alpha's and bravo's). The defences are the existing post-write
assert (guard-4614: after the write, re-run the script and require it to return the N you wrote; an unbolded own
index shows up there as N-1) and the SKILL.md line that says to write the index bold. NOT changed: branches 1
and 2, and the row-level `handoff to N=` filter. Left for its own unit: under the own-index rule that row filter
is redundant for rows (a forward reference later in a row cannot be its leftmost cell-head bold token) and
harmful (it erases the own index of any row whose text says "handoff to N=", guard-4614).

**Pinned by** `core/scripts/tests/test_fresh_eyes_series_n_probe.py`, 15 tests: the SKILL.md carries no
positional parameter and injection under `--cadence` is the identity on it; the call exists exactly once and no
inline `match(` returns; six shard shapes go through the real script on a temp world; a missing, empty or
agent-less read is fatal; the read is the store's. Mutation matrix, 14 runs on throwaway copies: the plumbed copy
passes 15 of 15, `exit 99` fails the 9 script tests (the seam reaches the copy), and each of 12 single-site
sabotages is killed by the test written for it. First `N=` per row is killed by the forward- and backward-pointer
fixtures, a missing cell anchor by the closing-bold row alone, every-token-in-a-row by row N=184 alone, a
`[^N]*` prefix by the capital-N fixture, a case-sensitive heading filter by the caps `HANDOFF` fixture, the
empty-read and unset-agent guards by their own tests, a mirror read by the source pin, and the four SKILL.md
sabotages by the SKILL.md tests. Not verified: a live `/fresh-eyes-review --cadence` run (the harness
substitution is simulated with guard-5508's regex; the invariant that no `$`-digit token exists holds for any
rule keyed on positional tokens).

## Why a wrong diagnosis kept this unfixable for a day

The prior note here read "zeta has 0 table rows, so its shape is a third one
neither branch reads" and left the probe alone. **zeta has 111 table rows.** Its
index is an INLINE token inside a cell — `| 2026-08-17 21:01 | … | **N=79 — THE
N=77 RECOVERY…** |`, and in older rows `… ** N=74, fresh-eyes, …` — so the cell
does not START with `N=`, which is the only thing branch 2 can see.

"No rows" pointed at a missing shape (nothing to do); "rows whose N= is not at the
cell head" points at a missing MATCH (one awk). A correct diagnosis was available
from `grep -cE '^\|'`, one command, and the note stood for a day. The 34 it
returned is a stray prose token, which is why it reads as plausible rather than as
an error — a wrong-but-well-formed N is the dangerous shape.

## Why the shard-index table is not a positive control

It is a hand-maintained prose cell with no writer and no check. echo's read
`| *(this node)* | 68– | (empty — next row lands here) |` for three consecutive
fires while N=68/69/70 sat in the tail directly below it — so using it as the
fallback anchor is precisely what produced the off-by-three. The trustworthy
anchor is the ROWS THEMSELVES. A wrong index is embarrassing; the real cost is the
wrong PRIOR POINT it carries into Decision Rule 11 — a wrong drift score and
therefore a wrong verdict.

## Why N is allocated at WRITE time (g-115-8055)

This line read the local mirror until 2026-08-27. Two independent defects, and
fixing only the first leaves the collision intact:

1. **SOURCE.** Under own-cloud `$WORLD_PATH` is a read-through cache, so the
   allocation could be computed from stale bytes (guard-157: default NO mirror,
   read the single authoritative source). `backend-cat.sh cat` is a pure
   to-memory authoritative read.
2. **SHELF LIFE — the load-bearing half.** N is a value DERIVED from a read, and
   the write happens many minutes later at Phase 8. `owncloud_backend` fences
   every PUT with `PutObject(IfMatch)`, which proves no LOST UPDATE and says
   NOTHING about whether the allocated VALUE is unique: box A reads 88 -> mints
   89 -> writes (fence passes); box B read 88 before A's write, mints 89, and B's
   write ALSO passes because `locked_rmw` re-reads and B's ETag is current at B's
   OWN write. Two N=89 sections in a file that stayed internally consistent
   throughout — so every drift and integrity probe reports `[match]` and nothing
   sees it. That is exactly how the 89a/89b collision was minted. (guard-5322,
   guard-1876: a measured verdict about mutable data has a shelf life.)

### The board line waits for the write-time N

The Phase-2 probe's max+1 is provisional until written: on 2026-09-02 two user-forced passes in two windows on ONE box (alpha, sessions 823b7471 and f056c8f8) both announced "N=123" here at 15:12/15:13; one minted it at 15:15, the other's re-probe refused the duplicate and its reading was folded into the N=123 block as a collision note. So the Phase 5.5 board line is posted after Phase 5.6 has allocated N, or carries no N. (Moved from the skill on 2026-12-15, g-306-718.)

## Historical: the alpha shard's in-file ORDERING block (relocated 2026-09-10, N=148)

Relocated VERBATIM out of the header of
`world/knowledge/tree/system/directive-lane-compliance/directive-lane-series-alpha.md`
(5,586 B), where it had been paying rent on every fire of a size-budgeted shard while
this file was already its documented home. The N=146 and N=147 handoffs both named this
relocation as the cheapest structural trim available; N=148 executed it. This is a MOVE,
not a deletion — nothing below is new, and the shard now carries a one-line pointer here.

Its lasting value is a worked catalogue of four different wrong-but-well-formed N probes,
each of which read as plausible rather than as an error. Note the `N&#61;` escapes are
deliberate and load-bearing: they keep this text from matching the very probes it
documents (`guard-1238` — never probe with a pattern the probe itself contains).

> **⚠ ORDERING — still take the MAX, but the two-region hazard is GONE.**
> **One command, unchanged and still correct:**
> `grep -oE 'N=[0-9]+' <this-file> | sed 's/N=//' | sort -n | tail -1`
>
> **SUPERSEDED 2026-08-05 (alpha) by the keep-newest-6 rollup below.** The
> warning this block replaced described **TWO append regions in OPPOSITE orders**
> (head newest-first N=35…N=8; tail oldest-first N=20…N=30) and told you to page to
> EOF for the tail. **That tail region no longer exists** — the rollup archived
> N=32 and older, leaving ONE region, newest-first, N=38…N=33. Its stated size
> (136,763 bytes / 1,948 lines / 2.27× the Read cap, "a Read returns lines 1–728
> and stops") is likewise stale: the file now reads whole. Following the old text
> today would send you hunting for N=20–N=30 in a file that no longer holds them.
> The full pre-rollup text survives verbatim in
> `world/knowledge/archive/directive-lane-series-alpha-2026-08-05.md`.
>
> **⚠ CANONICAL READ — PARENTHETICAL-ANCHORED. Corrected 2026-08-12 (alpha, N=66);
> the 2026-08-11 heading-anchored form below it is BROKEN and was broken on its own
> first real test.**
> **`grep -oE '^### Reading at [^(]*\(alpha, N&#61;[0-9]+' <file> | grep -oE '[0-9]+$' | sort -n | tail -1`**
>
> Substitute your own agent name for `alpha`. `[^(]*` cannot cross the opening paren,
> so the match stops at the FIRST `N&#61;` — the one inside the provenance parenthetical
> `(alpha, N&#61;NN, since ...)`, which is the only place an entry's own index appears.
>
> **The superseded form was:**
> `grep -oE '^### Reading at .*N&#61;[0-9]+' <file> | grep -oE '[0-9]+$' | sort -n | tail -1`
>
> **It fails because `.*` is GREEDY, so it matches the LAST `N&#61;` on the heading line,
> not the entry's own.** Measured 2026-08-12 the moment N=66 was appended: that heading
> cited the prior index twice in its summary (`N&#61;66 N&#61;65 N&#61;65` in line order), and the
> command returned **65** — the entry that had just been superseded. The failure direction
> is the OPPOSITE of the whole-file form's and worse: the whole-file form reads too HIGH
> (skipping an index), this one reads too LOW, so the next fire numbers itself 66 again,
> collides with a live entry, or concludes a fire already happened that never did.
>
> **This falsifies the sentence the 2026-08-11 fix rested on** — *"The heading-anchored
> form reads only entry HEADINGS, so prose cannot reach it."* Prose INSIDE a heading
> reaches it, and every entry in this series writes a summary into its own heading, so
> the exposure is structural rather than incidental. The fix narrowed WHICH LINES are
> read and left the within-line greediness untouched; `guard-1238`'s class (never probe
> with a pattern the probe itself contains) applies to the line as much as to the file.
> The parenthetical anchor closes both, and its one dependency — the
> `### Reading at ... (agent, N&#61;NN, since ...)` provenance shape — is a shape every
> entry already writes.
>
> Cross-check by eye against the newest heading when it matters. Positive control on
> this file at the time of the correction: the fixed form returns `66 65 64 62` for the
> four newest entries; the broken form returned `65` as the max.
>
> The whole-file MAX below (`grep -oE 'N&#61;[0-9]+' <file>`) is **not reliable and cannot
> be made reliable by discipline.** It matches the token ANYWHERE, and this file is a prose
> series *about* N-numbers — so any entry that cites a future, hypothetical, or partner's
> index silently raises the answer. Measured in one sitting: this fire wrote a forward
> reference to the next index in its own narrative and the command returned **one too high**;
> the warning written to prevent that recurrence cited two indices as examples and drove the
> answer **two too high**. The fix that removes the citation removes the warning's own
> teaching value — which is the proof the predicate, not the prose, is what is broken.
> This is `guard-1238`'s class (never probe with a pattern the probe itself contains), the
> same shape as needing the bracket in `pgrep -af "[r]un-full-suite"`.
>
> Consequence if you use the old form: you number yourself one or more past the real newest
> entry, **skipping an index silently**, or conclude a fire already happened that never did.
> The heading-anchored form reads only entry HEADINGS, so prose cannot reach it. Its one
> dependency is that the `### Reading at ...` heading shape holds — keep writing headings in
> that shape, and cross-check against the newest heading by eye when it matters.
>
> **Why the MAX command is kept anyway:** it was never a workaround for the two
> regions — it is the only read that cannot be fooled by *which end grew last*, and
> that hazard returns the moment anyone appends at the wrong end. The incidents it
> was forged from stand: N=34 took a tail read and was one edit from recording a
> phantom "~5 fires unrecorded, 129-goal hole in the series"; N=32 took the index
> from the cadence counter; N=33's remedy ("derive it from the FILE") was necessary
> and not sufficient. Before 2026-08-03 a truncated Read handed back **N=19 sitting
> where the newest point belongs**, so a successor obeying Phase 2.0 exactly read
> its own prior point **6.2pp too high, in the direction that hides a decline**.
> `guard-2288` and the normalization goal **g-115-4382** both still apply —
> g-115-4382's job is now to keep this file single-order, not to merge two.
>
> **Append new readings directly under `## Series — alpha`, newest-first.**

## Moved from the skill's Phase 2.0(a) (item 470)

Moved word for word from `.claude/skills/fresh-eyes-review/SKILL.md` Phase 2.0(a) on 2026-12-22 (LLM-reduction item 470). The skill keeps the call line and the use-time rules (write the index bold and re-run, re-run as the last step before the row or heading is written at Phase 5.6, no mirror fallback, positive-control the result) and points here. The notes around the call, above it and then below it:

```text
  #     ⚠ THE PROBE IS A SCRIPT, `core/scripts/fresh-eyes-series-n.sh` — NEVER INLINE IT
  #     HERE (g-115-10980). A skill body is rewritten with its invocation arguments, so
  #     the inline probe's positional parameter was replaced by its first argument,
  #     `--cadence`, and its table-row branch silently returned nothing (zeta read 34
  #     against 202).
  #     ⚠ ITS THREE BRANCHES ARE LOAD-BEARING. Do NOT union them, drop `-vi`, take the
  #     max WITHIN a row, take a row's FIRST `N=` (a row's own index is the bold `N=`
  #     that OPENS a cell; an earlier "carried from N=182" is not the row), or re-anchor
  #     branch 3 on `^[^N]*` (g-115-10215). Each returns a wrong-but-WELL-FORMED N, which
  #     reads as plausible rather than as an error. Every one is measured in
  #     `core/config/rationale/fresh-eyes-series-index-probe.md` — read it BEFORE
  #     touching the script. Write your own row's index BOLD (`| **N=k`) and re-run the
  #     script after the write: it must return the N you wrote (guard-4614).
  #     ⚠ READ THE AUTHORITATIVE STORE COPY, NOT $WORLD_PATH — AND RE-RUN THIS PROBE
  #     IMMEDIATELY BEFORE THE PHASE-8 WRITE (g-115-8055). Two independent defects, and
  #     fixing only the first leaves the collision intact: SOURCE ($WORLD_PATH is a
  #     read-through cache — guard-157) and SHELF LIFE, the load-bearing half (the PUT
  #     fence proves no LOST UPDATE and says NOTHING about whether the allocated VALUE
  #     is unique, so two boxes can mint the SAME N while every drift and integrity
  #     probe reports [match] — guard-5322, guard-1876). SO: allocate at WRITE time.
  #     Re-run this as the last step before writing the section heading and use THAT
  #     max+1; if the value moved, a peer allocated in the gap — take the new max.
  #     ⚠ FAIL LOUD, NEVER FALL BACK TO THE MIRROR. A failed authoritative read means N
  #     is unallocatable this pass; silently re-reading $WORLD_PATH restores the SOURCE
  #     defect at precisely the moment it is most likely to bite.
```

```text
  #     ⚠ POSITIVE-CONTROL WHATEVER THIS PROBE RETURNS (guard-2421) against a shard
  #     whose N you have confirmed FROM THE ROWS — and NOT against the shard-index
  #     table, a hand-maintained prose cell with no writer and no check that produced a
  #     live off-by-three. A wrong index is embarrassing; the real cost is the wrong
  #     PRIOR POINT it carries into Decision Rule 11 — a wrong drift score and therefore
  #     a wrong verdict.
```

## Why `--rules` reads the store copy, and why it cannot move N (item 494)

Phase 2.0(b) used to be a second, constant call right after the probe: grep the headers and rule
starts (`^(##|[0-9]+\. \*)`) of `directive-lane-compliance.md` and its folder's `*rules-*.md`
through `$WORLD_PATH`. `--prior --rules` prints that list under the prior point instead, so a fire
makes one call where it made two (LLM-reduction item 494).

It reads the STORE copy through `backend-cat.sh` (one `list` of the folder, then one `cat` per file),
not `$WORLD_PATH`: this script never reads the mirror, and
`test_the_probe_reads_the_store_never_the_mirror` pins that at source level. The block's header line
names the matching range read (`backend-cat.sh cat <file> | sed -n`), so the line numbers the model
uses and the copy it reads them from are the same one. On the local backend the two copies are one
file and the list is byte-for-byte today's grep with `world/` in place of the expanded path.

The step runs only after line 1 and the prior block are printed and ends on the exit code those set,
so it cannot change N, the prior point or the rc; on the early exits (rc 1, `series: none`, a shard
with no index) it prints nothing. Anything short of a full read prints `rules: not read (<why>)`,
never an empty list, and Phase 2.0(b) keeps the by-hand mirror grep for that case and for a missing
`rules:` line. `--rules` without `--prior` exits 2, as an unknown argument does.

## Cross-references

- guard-1922, guard-3487 — shard divergence and vacuous ordering classifiers
- guard-2653 — exclude forward-reference headings; guard-2421 — positive-control
  the probe before trusting it
- guard-157 — read the single authoritative source, not the mirror
- guard-5322, guard-1876 — a measured verdict about mutable data has a shelf life
- g-115-6690 — this SKILL.md is over its injection ceiling; g-115-8055 — the
  authoritative-read + write-time-allocation fix
- `world/readings/fresh-eyes-shard-readings.md` — the dated per-shard readings ledger
- `.claude/skills/fresh-eyes-review/SKILL.md` Phase 2.0 — consumer
- `core/scripts/fresh-eyes-series-n.sh` — the probe (g-115-10980); `core/scripts/tests/test_fresh_eyes_series_n_probe.py` — its pin
- guard-5508 (positional parameter in a skill body), guard-5784 (forward pointers in a heading or a field row),
  guard-4614 (assert the probe equals the N you wrote); g-115-8334 — the class-level lint, still open
