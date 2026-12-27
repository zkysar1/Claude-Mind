# Audit Baselines (`meta/audit-baselines.yaml`)

An **advisory ratchet** for drift metrics that can be measured but shouldn't
hard-gate everyday work. Each baseline records a single drift count that is
allowed to shrink but never grow.

## When to use

Create a new baseline entry ONLY when all three hold:

1. The metric is a **non-negative integer count of drift items** (dangling
   references, schema violations, stale docs — things that monotonically
   improve as they're fixed).
2. There is a **canonical audit script** that computes the current count
   deterministically in bounded time.
3. Hard-gating would be premature (historical drift exists; fixing it is
   someone's future work, not a release-blocker).

If the metric is a ratio, latency, or anything continuous — use a different
mechanism (gates, thresholds, alerts). Not this file.

## Seeding

**Measure the seed with the EXACT predicate that ships — never an exploratory
one.** While developing a ratchet you will run several throwaway greps to size
the problem. The number one of those produced is not the seed. Run the shipped
check, read the number IT reports, and seed that.

A seed measured by a different predicate is an answer to a question nobody will
ask again. The lucky failure is what happened in g-115-3560: seeded at 12 from
an exploratory regex, shipped a slightly broader one, and the check landed
**FAIL at 13/12** on its first run — caught immediately because the discrepancy
was loud. The unlucky failure is a seed measured by a *narrower* predicate,
which lands GREEN and silently encodes the wrong population as "no drift".

Seed **after** any repairs the same goal makes, not before, or the baseline
memorialises drift you already fixed. Then re-run the shipped check once and
confirm it reports `STABLE:` against the value you just wrote — a seed you have
not read back is a claim, not a measurement.

Same root as `guard-920@ayoai-mind` (a regression test must replicate the literal shape its
production call site passes, not the contract-ideal shape) and `rb-245@ayoai-mind` (verify
the population exists before believing a zero) — measure the real thing, not the
convenient stand-in.

**And check the PREDICATE before you check the number.** Everything above assumes
the shipped check is correct and only the seed is in question. A goal that
commissions a ratchet usually names its check in prose, and that phrasing has
typically never been executed — it was written to describe the defect, not to
bound a population. Measured g-115-9541: the goal prescribed "grep for
BASH_SOURCE or `rev-parse --show-toplevel` under the world scripts dir", which
matches **174 files** on the live corpus, because nearly every script
legitimately uses BASH_SOURCE to locate ITSELF. Seeding that faithfully would
have shipped a permanently-red check (`guard-329@ayoai-mind`, `guard-574@ayoai-mind`) whose first
honest reading is "everything is broken". The narrowed four-condition predicate
that shipped reports 8. One `--list` run against the real corpus separates a
wrong number from a wrong question (`guard-5994@ayoai-mind`).

## Schema

```yaml
<metric_key>:                    # unique, kebab-case (e.g., learning_routing_drift)
  baseline: <int>                # lowest count ever recorded
  last_recorded: <ISO timestamp> # local system time, %Y-%m-%dT%H:%M:%S
  last_verdict: seeded | stable | ratcheted | regressed | held
  history:                       # bounded — last 50 entries
    - recorded_at: <ISO>
      drift_total: <int>
      verdict: <string>
      hostname: <name>                      # box that recorded the row; absent on older rows
      breakdown: {<component>: <int>, ...}  # optional, domain-specific
                 # a tree-derived ratchet also records head: <git sha>, dirty: <int> (see below)
```

Multiple metric keys coexist in one file. Writers append to `history` and
rewrite `baseline` / `last_recorded` / `last_verdict` atomically
(`.yaml.tmp → rename`).

## Verdicts

- `seeded` — first run; baseline = current count. Future runs compare against it.
- `stable` — current == baseline. No change.
- `ratcheted` — current < baseline. Baseline shrinks to current (one-way).
- `regressed` — current > baseline. Baseline **does not grow**. Surfaces as a warning.
- `held` — displaced-id lane only: a reading that may not set or lower the floor (see below).

## Merge across boxes

The file is merge-protected: when two boxes' copies diverge,
`coordination_merge.merge_audit_baselines` merges them per metric key. That handler is
the source of truth; each row below was confirmed by running it on synthetic entries.

| Field | Merge rule |
|---|---|
| `baseline` | MIN of the two sides. A merge never grows it. |
| `history` | Content-union of the two lists; identical rows collapse, and rows that differ in any field (a `breakdown.head`, say) both stay. |
| `last_recorded` | The later of the two. |
| `last_verdict` | The verdict of the side that recorded last. |
| Every other key (`matcher`, `unit`, anything new) | Taken WHOLE from the side whose canonical JSON sorts higher; a key on one side only is kept. There is no per-key rule. |

The last row is the trap for a new field. `baseline` sorts first in that canonical JSON,
so the winning side is typically the one with the HIGHER baseline, and a value stored
beside the scalar can come from a different reading than the MIN baseline next to it.
Measured: with baselines 444 and 446 the merged baseline was 444 and the merged extra
key was the 446 side's. A field that must survive a merge needs its own rule in the
handler first, and that rule must reach every box before any box writes the field.

A field INSIDE a history row is not that trap: the row is kept or collapsed whole, so what
it carries rides along and nothing has to reach a box first. The unchecked-write ratchet
records `head` and `dirty` there (see "Localising a regression"); a test merges rows that
carry them and checks both sides' rows stay and the baseline is still the MIN.

## Correcting a baseline

No ratchet writer raises a baseline (a regression keeps the old floor) and the cross-box
merge keeps the lower side, so a baseline moves only down. A `regressed` verdict clears
when the count comes back to the baseline: fix the drift and the next run reads `stable`
or `ratcheted`.

**Do not hand-edit `baseline` to a higher number.** The Edit tool reports success and the
number comes back (g-115-9813). Two mechanisms undo it, both in the own-cloud sync lanes:

- If a peer has moved the file since your last sync, the push of your edit is a union
  merge. `merge_audit_baselines` keeps the lower `baseline`, the merged bytes are written
  over your local file, and the push reports a landing counter (`*_merged`) that the
  PostToolUse hook counts as landed. Before 2026-09-15 (g-115-8029) the hook lane passed no
  manifest baseline, so EVERY edit of an existing object took this path, with no peer
  involved.
- If no peer had moved it, the edit lands, and the next peer push undoes it: peers write
  this file continuously, and a push from a copy that still carries the old floor merges
  back to the MIN.

`core/scripts/tests/test_audit_baselines_hand_raise_g115_9813.py` pins both against the real
sync lanes (simulated store, one manifest per machine), with a control (no handler: the
divergence freezes and nothing is lowered) and a counterfactual (a MAX handler lets the edit
stick). A local backend has no merge, so an edit there sticks and says nothing about the
fleet (guard-1943@ayoai-mind).

When the count moved because the PREDICATE did (a matcher widened, a population derived
differently, a parser re-spelled), the stored floor and the new reading measure different
things, and no writer can repair that in place:

| The new predicate counts | What to do |
|---|---|
| LOWER | Land the measuring code on every box before any box records (guard-6633@ayoai-mind). The first box to record sinks the shared floor and pins every un-upgraded peer at `regressed`. |
| HIGHER | Start a NEW metric key in the same change, named for the predicate generation. It seeds on its first run and is MIN-merged only against readings of the same predicate; the old key stays as history. Re-seeding the SAME key holds only while no peer still carries the old entry; a peer that does merges it back to the lower baseline (`experience_orphan_traces` was re-seeded on 2026-09-15, its entry now starting at a `seeded` row of 422, and has held). A new key has no old entry to merge against. It has been used twice on this file. First: `goal_field_distinct_keys` became `goal_field_undeclared_names` in g-115-8691 (commit 4784d47465, 2026-10-03). The new key seeded at 3 on 2026-10-03T10:11:25 and its 15 rows through 19:07:22 are one `seeded` and 14 `stable`; the old key stayed in the file, its last row at 10:54:55, until a reset dropped it in October; it is archived and was not restored, because nothing reads or writes it. Second: `human_blocked_goals` became `human_blocked_work_goals` in g-115-13265 (2026-11-09), when open owner questions were counted apart (reported as `owner_questions_open`, with no key of their own). Judge HIGHER against the STORED FLOOR, not against the last reading: the new predicate read 16 where the old one read 26, which looks LOWER, but the floor stored for the old key was 9, so the old key could only read `regressed` against a floor that cannot rise. The new key seeded at 16 on 2026-11-09T22:37:22 and read `stable` on the next run; the old key stays in the file with its floor of 9 and nothing on the new code writes it. |
| DIFFERENT PER BOX for a reason other than drift (each box's checkout, an uncommitted edit) | Measure something every box computes identically (rb-6062@ayoai-mind). Otherwise the floor is the lowest reading any box ever took, from whatever tree it had. |

## Restoring keys a reset dropped

A key can leave the file with no person or ratchet removing it: a test that copies the live file, overwrites it and
restores the copy later, or a plain write of a stale copy over keys another writer added meanwhile. Nothing reports
it. An absent key makes its ratchet read `seeded` at the current count, which forgives the floor on the next run,
and a presence check on that key is false. Repair it in this order:

1. **Enumerate every copy and archive it before deciding anything.** The live file, any `*.race-test-backup.*` or
   other stranded copy, `.history`, any lost-keys snapshot. Copy (never move) the stranded ones outside `meta/` with
   a `RECEIPT.*` listing count, bytes and sha256, then read the archive back from the store (`backend-cat.sh head`
   must say `[match]`): a shell `cp` is pushed by a sweep, not at once (`owncloud-flush.sh` forces it).
2. **Decide each absent key from its recorder, not from its name.** Search the producers' key constants AND their key
   formats: a key built as `prefix_{role}` is invisible to an exact-name grep, and `context_diet_iters_per_compaction_worker`
   was nearly retired as producer-less on that search. RESTORE when a script records the key or a check reads it.
   RETIRE when neither does; the block stays in the archive.
3. **Take the newest block per key, whole and verbatim** (`baseline`, `history`, every other field) from the
   archive copy, after a sha256 check. Do not blend copies. An older, lower baseline can belong to an earlier
   predicate generation (the table above), and a blend is a state no ratchet ever wrote. Note the lower figures in the
   receipt; a ratchet's owner can re-seed deliberately.
4. **Insert only, through `_fileops.locked_modify_yaml`**, which refreshes from the store inside the lock, so another
   box's rows land first. A key that is already present is left alone. The modifier can be re-run by the retry wrapper,
   so reset its outcome container whole at entry (rb-2162@ayoai-mind). Run it as a dry run first that prints each block.

   ```python
   def modifier(data):
       outcome.clear(); outcome.update(inserted=[], kept=[])      # whole reset at entry
       data = dict(data or {})
       for key, block in wanted.items():
           outcome["kept" if key in data else "inserted"].append(key)
           data.setdefault(key, copy.deepcopy(block))
       return data
   locked_modify_yaml(BASELINES, modifier, initial={})
   ```
5. **Read it back in a separate process.** Every restored key is a dict carrying `baseline` and a non-empty `history`;
   no key that was there is gone; the store's md5 equals the local file's. Do not compare the other keys against a copy
   taken minutes earlier: lanes on other boxes add rows in between, and the write refreshes first.
6. **The proof of repair is the recorder's next run.** It must read `stable`, `ratcheted` or `regressed`. `seeded` again
   means the key is still absent or was re-seeded (rb-7390@ayoai-mind).
7. **Remove stranded copies with `backend.delete(path)`, one exact name at a time, never `rm`.** A plain delete of a
   mirrored file leaves the store object, and read-through brings the file back. Re-list the store afterwards. The
   removal holds on this box only: a peer that still has a copy re-creates the store object when its sweep next HEADs
   the path (guard-7748@ayoai-mind), and the deletion record `world_delete.py` writes covers the world root alone, so a `meta/`
   removal has none. Re-count a day later (`ls "$META_PATH" | grep -c race-test-backup`); a non-zero count is a
   returned copy, and the archive already holds it.

**Survival is a separate claim from repair.** Steps 5 and 6 prove the restore landed. They cannot prove it outlives the
fleet's writes, because a write that read back clean can be undone later by a peer's stale copy (rb-3632@ayoai-mind). Measure
survival by pre-registering it: after N days, read the store of record (`backend-cat.sh cat meta/audit-baselines.yaml`,
not the mirror) and test that each restored key is a dict with `baseline` at or under its restored floor AND a history
row carrying the `recorded_at` and hostname the recorder wrote on its first run after the restore. The fingerprint row
is the load-bearing half: the floor alone passes a re-seed that lands at or under it, and the row does not. Add the
ratchet's own `--dry-run --json` as a second, independent read. Measured once: the 2026-10-31 restore of
`tree_unaccounted_files` and `tree_unlinked_files` held about 7 d 13 h across seven further readings from five hosts,
none of them `seeded` (hypothesis `2026-10-31_restored-census-keys-keep-continuity-7d`, CONFIRMED at 0.55, g-115-13074).
Not read: whether the writer that dropped the keys in October ran again inside that window (no new `*.race-test-backup.*`
copy appeared, but a clean run deletes its own), so the one instance shows survival under ordinary fleet writes only.

Never copy an archived file over the live one, and never copy it back into `meta/` under its stranded name.

## Change since the last reading

A REGRESSED line is a distance from a baseline that only shrinks, so a count that worsened
overnight and one that has sat unchanged for two weeks print the same shape. A lane that
records a reading also prints a `since last reading:` line saying whether the count moved
since THIS box last recorded one:

```
unchanged since 2026-10-03T16:50:38 (1h21m ago) on <host>: 25
worsened since 2026-10-03T16:50:38 (1h21m ago) on <host>: 22 -> 25 (+3)
improved since 2026-10-03T16:50:38 (1h21m ago) on <host>: 25 -> 22 (-3)
no earlier reading from this box (<host>) among the 50 recorded; 50 earlier row(s) carry no hostname
```

`core/scripts/_ratchet_delta.py` computes it from `history`, so nothing is stored beside
`baseline`. Four rules hold it together:

- **Per box.** The merged history interleaves boxes whose populations differ, so the last row
  is often another box's. Only rows carrying this box's `hostname` count, and rows with none
  (written before the attribution) match no box.
- **By time.** The merge sorts `history` by canonical content, so the newest row of this box
  is found by `recorded_at`, never by position.
- **No goal id in the line.** A tracking-goal id printed in tool output outlives the goal and
  tells later readers the defect is covered (guard-3263@ayoai-mind).
- **Read before the append.** The comparison is made inside the lane's lock, before the new
  row is added, so a row is never its own predecessor.

Wired into the lanes of the precheck deferrable tier that keep a baseline (no spelled-out
count: it goes stale the moment the next lane lands): unchecked-write, goal-field-census,
stalled-goal, domain-term, domain-leak-marker, domain-leak-hostname and displaced-id. A lane
with no baseline has no history to compare and prints no such line. The displaced-id lane also
records `reading_age_h` in each row, the age in hours of the cached audit reading the row rests
on, because its audit is cached and never run inside the lane.

Rollout is order-independent. `hostname` sits inside a history row, which the merge unions by
content, and a box still on the old code writes rows without it: the lookup skips them and the
first run after an upgrade prints the "no earlier reading" form until that box has recorded a
row of its own. Nothing here changes a matcher, a predicate or a count, so the
land-fleet-wide-first rule for a change that lowers a MIN-merged metric (guard-6633@ayoai-mind) does not
apply.

## When a reading is recorded

A run that read exactly what this box's newest row already says adds nothing to `history`, and
writing the whole store for it is not free: every write is a new version of the shared store. A
lane asks `reading_is_news` (`core/scripts/_ratchet_delta.py`) before it appends. When the
answer is no it returns the store as it read it, and `locked_modify_yaml(..., skip_if_unchanged=True)`
turns that into no write at all: no row, no `last_recorded`, no version. The run still prints its
verdict and the `since last reading:` line, which come from the run and not from the store.

A reading is news when any of these holds, judged against THIS box's newest row:

- the box has no row yet, a box still on the code that wrote no `hostname` included;
- the count, the verdict or the `breakdown` differs outside `PROVENANCE_KEYS`
  (`head`, `dirty`, `untracked`): those three say which checkout was read, not what it held,
  and change with every commit, so a reading that differs only in them is not news;
- the row is 24 hours old or older (the `heartbeat_hours` default, 24.0), so an unchanged box
  still leaves a row a day and a box that stopped running is told from one with nothing to report;
- the row's stamp will not parse or lies in the future, so it cannot say how old it is.

A run that lowers the baseline always records, whatever the row says. A key settles in two runs: a
seeded row, then a stable one (the verdict changed), after which the lane is silent until something
moves. For a reader: `last_recorded` and `last_verdict` name the last RECORDED row, up to a day
behind the last run; `since last reading:` measures from that row; a standing REGRESSED is one row,
not one per run, so the 50-row window reaches back days rather than hours.

Wired into six lanes: unchecked-write, goal-field-census, displaced-id, domain-term,
domain-leak-marker and domain-leak-hostname. Every other lane that keeps a baseline still appends on
every run; stalled-goal in particular gates its own cadence on `last_recorded` and must. Rollout is
order-independent: a box still on the old code keeps appending, and the merge unions its rows with
the rest. The displaced-id lane writes `hostname` in its rows from this change on; its older rows
carry none, match no box and leave through the 50-row cap. Tests:
`core/scripts/tests/test_ratchet_news_suppression.py`.

The displaced-id lane counts, under the key `displaced_id_window_citations`, the citations that could
still mean a moved record by its old id: those dated between that record's creation and the move
(g-306-814; the rule is in `displaced-id-ratchet.py`). A citation of the id's current occupant written
later, and prose or code citations, are printed as outside the window and do not raise the floor. The
row that sets or lowers the floor carries the cells it counted, and a reading above the floor prints
the cells added and removed since (see "Localising a regression"). A board date segment exists only on
some boxes (a box keeps as many as its retention allows), so its citations are left out and printed as
`box-local citations not counted`: a MIN-merged floor that included them put the floor at the lowest
box and read REGRESSED on every other box with nothing regressed (guard-6519@ayoai-mind). Each change
of what is counted takes a fresh key, because a MIN merge cannot raise an earlier floor, and a box on
the old code keeps reading and recording its own key, so the land-fleet-wide-first rule
(guard-6633@ayoai-mind) has nothing to order. The earlier keys stay in the file as history and current
code no longer writes them.

A box that reads less than the corpus may not set or lower that floor (g-378-19778). On 2026-12-23
one partial box recorded 349 against a floor of 1131, with 15 new dangling ids, and the MIN merge
kept it, so every full box read `regressed`. A first reading, or one below the floor, takes the
verdict `held` when it carries a new dangling id or is more than 10 percent, and more than 10
citations, under the floor: it is printed and recorded, the floor does not move, and the battery lane
fires on it. A rise still reads `regressed`. A repair large enough to be held needs a fresh key, not
a lower floor. `displaced_id_portable_citations` holds the 349.

## Localising a regression

A ratchet records a count, so a regression arrives as "+N" with nothing naming the sites.
Do not persist the members beside `baseline` (see above). Where the counted corpus is not tracked in
git, the row that sets the floor may carry them inside itself, as the displaced-id lane does with its
`inventory` (a field inside a history row rides the content union). When the counted corpus is tracked in git,
rebuild the old corpus from its revision, run the CURRENT audit over both, and diff the
audit's own records. For the unchecked-write ratchet,
`bash core/scripts/unchecked-write-audit.sh --new-since baseline` names the sites that
joined (and left) the unverified set since the recorded baseline reading, and the
ratchet's REGRESSED line prints that command. Each history row records the checkout it
was read from: `breakdown.head` (the git HEAD) and `breakdown.dirty` (how many audited
inputs differed from it, untracked included), so a floor traces to the tree that set it
and `baseline` rebuilds exactly that head. A row written before those fields existed
carries none, and the last commit at or before its time stands in; a head this checkout
does not hold falls back the same way and says so. `--new-since <rev>` and
`--until <rev>` name the revisions explicitly. The command reads this file and writes
nothing. Why this design: `core/config/rationale/unchecked-write-delta-localisation.md`.

## Integration with /verify-learning

Each baseline gets one check in the verify-learning registry,
`core/config/verify-learning-checks.jsonl` (add it with `bash core/scripts/verify-check-registry.sh
add`, never inline in SKILL.md, which the injection ceiling truncates). The shape:

```
Check: <metric> stable or ratcheted down. Bash: `bash core/scripts/<name>-ratchet.sh`
→ expect exit 0 and a status line starting with `STABLE:` or `RATCHETED:`.
A `REGRESSED:` line means new drift was introduced since the last baseline.
```

Default exit-0-always keeps verify-learning runs unblocked. Opt-in hard-gating
via `VERIFY_LEARNING_DRIFT_HARD_GATE=1` in the env if a specific metric has
matured enough to be load-bearing.

## Reference implementation

`core/scripts/learning-routing-ratchet.{py,sh}` — the first baseline, tracking
cross-reference drift across reasoning-bank, guardrails, pipeline, experience,
pattern-signatures, and the knowledge tree. Baseline seeded 2026-04-23 at 0.

## Anti-patterns

- Baselining a ratio or continuous metric (wrong tool — use a gate)
- Seeding from an exploratory measurement instead of the shipped predicate's own
  output (see § Seeding — a narrower stand-in seeds GREEN and hides the drift)
- Seeding a predicate the commissioning goal NAMED but nobody RAN — that is a
  wrong question, not a wrong number, and it ships permanently red (`guard-5994@ayoai-mind`)
- Letting the baseline grow on regression (defeats the ratchet)
- Hand-editing `baseline` upward, or re-seeding the same key after a predicate change: the
  merge reverts it (see § Correcting a baseline)
- Storing a member set, or any new key, beside `baseline`: the merge takes every key it
  has no rule for whole from one side, so it can disagree with the MIN baseline it sits
  next to (see § Merge across boxes)
- Keeping unbounded history (current cap: 50 entries, enforced by writer)
- Reading `history[-1]` as "the last reading": after a merge the list is ordered by content, not
  by time, and it interleaves boxes (see § Change since the last reading)
- Using this file as a dashboard replacement (it's a guard, not a feed)
