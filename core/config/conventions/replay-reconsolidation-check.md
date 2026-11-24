# Replay Reconsolidation Check: the per-pick encoded-ness test

The ONE durable definition of the check the replay skill's Step 4 runs on each replayed
record: does any stored entry already STATE this record's lesson? Before this file the test
lived only in the append-only readings ledger, so each runner rebuilt it from the ledger's
tail and each rebuild drifted (the measured drift is in the ledger's Run 122, 123, 128, 131,
132 and 137 sections; they are evidence, not part of the definition). Origin: g-115-12626.

Both error directions read toward NEIGHBOUR-ONLY / NOT ENCODED. That licenses duplicate
reasoning-bank and guardrail entries and makes the per-run tally non-comparable across runs.

## 1. The test sentence and the three verdict words

THE TEST: **the cited entry's TEXT states the record's lesson.** Whole text, every field
(an `action_hint`, an amendment and a rationale all count). Not "does the entry call the
lesson encoded", not a title or rule scan, not the top few hits' metadata.

| Verdict | Meaning |
|---|---|
| `ENCODED-STATED` (STATED) | At least one stored entry's text states the lesson. Name the entry and quote the clause. |
| `NEIGHBOUR-ONLY` | Entries name the mechanism, the topic or a member of the family, but none states THIS record's own lesson (for example its falsification). |
| `NOT ENCODED` | After every step in sections 2 and 3, nothing in any store states or neighbours it. |

A BARE record (no outcome narrative, g-115-10108) can support a STATED verdict only for the
claim it makes; it cannot support a verdict about a lesson its narrative never carried.
A tally from a different test is not comparable with a run's tally: say which test produced
each number.

## 2. The three query shapes (all three, before any non-STATED label)

1. **Claim-keyed**: `retrieve.sh --category "<the record's claim>" --depth shallow --read-only --full-content`.
2. **Mechanism-keyed**: the same call keyed on the MECHANISM, in its own words. A category-keyed
   lookup can return nothing where a mechanism phrase finds the stored lesson at rank 2 of 20
   (rb-100691@ayoai-mind). Never one concatenated query.
3. **Entity-keyed**: the record's FULL id, then its date-free slug, as an exact string over the
   COMPLETE rows of both memory stores (guardrails and reasoning bank) and, with `grep -r -l -F`,
   over the knowledge tree and the world conventions. Read each hit whole.

Then follow the record's OWN forward pointers by id (a reflection note or resolution note
that names an entry): fetch that entry and read it. That recovery found stating entries the
three queries missed.

## 3. The whole-entry sweep (required; never a top-N display)

Entries cite records TRUNCATED: a slug stem plus the resolving goal id, so an exact full-slug
test cannot match them, and the stating entry can sit below the displayed top N (rb-13272@ayoai-mind,
rb-8710@ayoai-mind's case: rank 7 of 20, a truncated slug).

Over EVERY entry the retrievals returned, read the whole text and match on the slug-stem
tokens and the record's resolving goal ids, with a positive control (an entry known to cite
the record must be found) printed beside the count. State the cap and the number of distinct
entries swept. A first view cut at a fixed width hides stating text that starts later
(guard-1421@ayoai-mind): read the whole text of every independent candidate before labelling it a
neighbour.

A sub-lesson for which no screen had a hit-bearing control is labelled UNSCREENED, never
NOT ENCODED.

## 4. Crediting a stating entry: the independence test

Section 3 finds entries that state the lesson; crediting one (`times_helpful`) needs more,
because a rail built FROM the replayed record is not independent confirmation of it
(rb-12101@ayoai-mind, guard-2019@ayoai-mind). Credit only a rail that satisfies ALL of:

1. created BEFORE the record formed;
2. shares no goal id with the record or its resolving goals;
3. cites neither the record's id nor its slug, in its source or in any amendment;
4. does not restate the record's own measured figures (read the text: a rail created minutes
   after the resolve stamp that restates the outcome is derived even when 1 to 3 pass);
5. is not a rail the resolution names as the lesson the formation did not apply (it passes the
   letter of 1 to 4 and fails their purpose).

Read amendment dates against the resolution date. A rail extended once per instance reads
derived for every later pick that cites it. A pair credited at an earlier replay of the same
record is the same event: do not credit it twice. An id-keyed search followed by a credit
step records zero credits by construction (the independent rails are exactly the ones an id
search cannot list), so the mechanism sweep stays a required step.

## 5. Sentence for a delegate's brief

"For each pick, label it only after you have run the claim-keyed, mechanism-keyed and
entity-keyed searches (full id, then date-free slug, over the complete rows of both memory
stores and the tree), followed the record's forward pointers, and read the WHOLE text of every
entry the retrievals returned for the slug-stem tokens and goal ids; a label is STATED when an
entry's text states the lesson (name the entry and quote the clause), and a delegate's
NEIGHBOUR-ONLY or NOT ENCODED row is a lead for the reducer to re-check, never a final
verdict (rb-13272@ayoai-mind, g-115-12626)."

## Cross-references

- `.claude/skills/replay/SKILL.md` Step 4 (the pointer to this file)
- the readings ledger's NEXT RUN paragraph (points here instead of restating the method)
- rb-13272@ayoai-mind, rb-8710@ayoai-mind (truncated citations), rb-12101@ayoai-mind and guard-2019@ayoai-mind (independence), guard-1421@ayoai-mind
  (width-truncated text is unread), rb-100691@ayoai-mind (mechanism-keyed query), rb-10008@ayoai-mind and sig-55
  (a prose rule does not execute under context pressure: a script that prints the matching
  field beside each pick is a possible follow-up, not built here)
