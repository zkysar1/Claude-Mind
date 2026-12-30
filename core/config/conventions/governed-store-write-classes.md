# Governed-Store Write Classes: Merge-Protected vs Fence-Only

Every governed store falls into exactly one of two write classes, and the class
decides what a writer MUST do. Nothing recorded this before g-115-3295, so the
two classes were treated identically and conclusions drawn about one silently
transferred to the other — which is how `meta_yaml` was left on the unsafe
pattern while two of its own siblings were fixed.

## The two classes

| | Class (a) MERGE-PROTECTED | Class (b) FENCE-ONLY |
|---|---|---|
| Definition | `coordination_merge.merge_handler_for(path)` returns a handler | it returns `None` |
| What happens on a conflict | the backend reconciles the two versions commutatively | the backend **freezes** the path — nothing reconciles below the write |
| Therefore the fence is | one defense among two | **the whole defense** |
| A stale fence is | recoverable — the merge lands the peer's write | a **permanent wedge**, no self-recovery |
| Writer requirement | fenced write is sufficient | **MUST** use `locked_rmw` + a `force_fresh` read, both inside one cycle |

The asymmetry is the entire point: for class (b) a stale If-Match token means
every PUT fences against an etag the remote no longer has, and the 412 repeats
forever against a remote that never changes (rb-2639@ayoai-mind — a per-object, per-box
DEADLOCK, not transient contention). Class (a) degrades; class (b) wedges.

## How to classify a store (one lookup, no judgment)

`merge_handler_for` in `core/scripts/coordination_merge.py` dispatches on
**basename**, against the `_HANDLERS` dict (91 entries measured 2026-08-26 by
`py -3 -c "import sys;sys.path.insert(0,'core/scripts');import coordination_merge as m;print(len(m._HANDLERS))"`
— re-derive rather than trusting this number, and do NOT use
`grep -c '^\s*"[^"]*":\s*merge_'`, which this file prescribed until 2026-08-26:
it is not scoped to `_HANDLERS` and also matches the split-store kind->handler
map in the same file, overcounting by exactly the 2 extension-less keys
`guardrails` and `reasoning-bank` — 93 vs 91, measured. A counting command that
matches a second dict in the same file is the same defect class this section
already warns about one paragraph down), plus **TWELVE path-pattern branches that run
BEFORE the dict lookup** (the function's docstring numbers them; this table mirrors it):

| # | Pattern | Effect |
|---|---|---|
| 1 | `.../team-state/agents/<name>.yaml` | registers — basenames are per-agent |
| 2 | `.../health/<YYYY-MM-DD>.jsonl` | registers — basenames are dates (g-306-118-e) |
| 3 | `<kind>-<YYYY-MM-DD>.jsonl` for reasoning-bank / guardrails | registers — routed to that store's OWN id-keyed handler, not append-only (g-358-05) |
| 4 | `gate-firings-<YYYY-MM-DD>.jsonl` | registers — routed to the legacy file's `merge_append_only_jsonl` (g-358-08 / g-328-51 cutover, 2026-08-17). Measured BEFORE registration: `merge_handler_for("meta/gate-firings-2026-08-17.jsonl")` was `None` — the hottest dynamic-basename store in the fleet (every box flushes into the same live segment at every iteration close) was class (b) while the legacy file it replaces had always been class (a). Cure chosen per guard-1816@ayoai-mind: handler-registration, NOT a writer conversion, because the writer (`gate-firings-flush.py` → `locked_modify_jsonl`) already satisfies the class-(b) pattern AND the segment has no removal path (store-hygiene G5's age-cap keys on the legacy basename), so a line-union can never resurrect a deletion |
| 5 | `core/config/**` | **un**-registers — a registered basename that also names an immutable framework config is deliberately NOT merged (g-115-3997) |
| 6 | `world/knowledge/tree/**/*.md` | registers — section-union (g-115-7071). 1,555 unique basenames make per-node registration structurally impossible, so this is the same unenumerable-basename cure as 1-4 applied to tree nodes rather than to a JSONL segment |
| 7 | `**/telemetry/**/*.jsonl` | registers — line-union (g-115-6947). **EXTENSION-DISCRIMINATED**, and matched at ANY depth. The same tree holds 1,145 `*.json` SNAPSHOTS against 6 `*.jsonl` streams; a snapshot is one JSON object (last-writer-wins) and a line-union over it concatenates two versions into invalid JSON — so widening this to a bare `telemetry/` directory prefix would turn the cure into the next corruption. The snapshots are additionally session-UUID / port-keyed machine-local telemetry, which guard-1055@ayoai-mind's scope correction (g-115-3863) routes to `.gitignore` rather than to this registry. Path-pattern rather than basename because the wedge is a property of the directory's write pattern: `zakpod1-thermal.jsonl` froze for 60 consecutive `diverged_skipped` sweeps, and a basename cure was re-litigated ONE DAY later when a second specimen (`bridge-sessions/<port>/…`) turned up frozen two levels down |
| 8 | `productivity-snapshots-<YYYY-MM-DD>.jsonl` | registers — routed to the legacy file's append-only handler (g-358-49) |
| 9 | `world/audit-reports/*.jsonl` | registers — line-union (g-115-9645). Extension-discriminated and matched on the IMMEDIATE parent: the directory also holds non-`.jsonl` files, and its `close-reviews/` subdir is a class (b) fence-only store |
| 10 | `world/board/<registered>.jsonl` | swaps — a basename registered to the plain line-union is routed to its rotation-aware variant `merge_rotated_board_jsonl` (g-358-81). It changes WHICH handler, never whether one exists, so for it a dict grep names the wrong function |
| 11 | `retrieval-trace-<YYYY-MM-DD>.jsonl` | registers — inherits whatever `_HANDLERS` registers for the legacy file (g-358-220) |
| 12 | `world/audit-reports/goal-note-archive/*.md` | registers — chunk-union, `merge_note_archive_md` (g-115-15006). Each sink is named `<goal>.<field>.md`, so no basename entry can hold the store; `.history` copies are excluded for branch 9's reason |

```bash
# authoritative, and cheaper than reasoning about it
py -3 -c "import sys; sys.path.insert(0,'core/scripts'); import coordination_merge as m; print(m.merge_handler_for('<repo-relative path>'))"
```

A non-`None` return means class (a). `None` means class (b).

**Do NOT substitute a grep of the dict for that call — it is wrong in BOTH
directions.** Branches 1-4 make a store class (a) with *no* basename entry,
so a grep reports a false (b) on every agent shard, every health ledger and
every date segment; branch 5 makes a path class (b) *despite* a basename entry,
so a grep reports a false (a) on the three colliding `core/config` names. The
grep form was
documented here as authoritative until 2026-08-02, and its first failure mode
(shards) already existed when it was written. Resolve per PATH, through the
function; a basename is an input to the answer, not the answer.

## The prior question: does this store sync at all? (class (c), g-115-3992)

The lookup above answers "is there a handler." It does **not** answer "can this
path ever conflict," and for a machine-local store the answer is no — it is
never mirrored to S3, so no peer can diverge from it, so there is no 412, no
freeze, and no wedge. Such a store reads as class (b) by the lookup while
carrying **none of class (b)'s risk**, and a handler registered for it is dead
code that will never be reached.

Ask the prior question first. The authoritative predicate is
`owncloud_backend._machine_local`:

```python
# the _EXCLUDE_DIRS directory prune AND the basename policy — both legs
from owncloud_sync import _is_machine_local, _EXCLUDE_DIRS
any(seg in _EXCLUDE_DIRS for seg in rel.parts[:-1]) \
    or _is_machine_local(p.name, prefix, full_path=p, root_path=root)
```

**Calling `_is_machine_local` alone is the trap** — it deliberately does not
test `_EXCLUDE_DIRS` (that is the sync-walk's dirnames prune, not a per-file
rule; see the NOTE in its caller). Measured 2026-07-30: the one-leg form reports
`world/presence/<agent>.jsonl` as syncing when `presence` is an excluded
directory. One leg gives a confidently wrong answer, not an error.

Two further traps in the same family, both measured on the same pass:

- **`.gitattributes merge=ayoai-ledger` is not evidence a path is governed.**
  The whole `/.mind-data/` tree is gitignored, so git never merges any of it —
  yet `git check-attr merge` still reports `ayoai-ledger` for all 255 candidate
  files, because it matches path STRINGS regardless of tracking. A population
  derived from `check-attr` therefore looks authoritative and is inflated. The
  live consumer of the registry for these paths is
  `owncloud_backend._coordination_merge_handler` (the both-diverged 412
  reconcile), **not** git.
- **"Absent from `_HANDLERS`" is not "untriaged."** Several stores are
  deliberately unregistered with the reason recorded in a *comment block*
  adjacent to the dict — derived caches, basename collisions, writerless stubs,
  rewrite-path stores whose union would resurrect deletes (guard-1816@ayoai-mind). A
  predicate that reads only the dict re-opens settled questions and can lead a
  reader to "fix" a disqualification back into a regression. Read the comments,
  not just the keys.

Net effect when these were applied to one real 18-store population: 9 were
machine-local (out of scope entirely), 1 was already disqualified by a recorded
writer read, 1 could not be certified append-only, and 2 were genuinely
registerable — so the lookup-only predicate had overstated the work ~6x and
pointed at one change that would have been an active regression.

## The other prior question: may THIS BOX write this store? (ownership, g-365-12)

Classes (a), (b) and (c) all answer questions about the STORE. None of them
answers whether the BOX running the writer is permitted to push it — and under
own-cloud that is a separate gate with its own failure mode.

Agent-dir ownership is the LIVE DDB runner claim (`owncloud_sync._owned_agents`,
fail-safe empty set). A box owns only the agents whose runner claim it holds, so
an assistant-mode chat session — which holds no claim — owns NOTHING, and
`sync_file` skips every push under `agents/<peer>/**` with reason `peer_agent`
(`owncloud_sync.py`). The write lands locally and never reaches S3. The
owned-prune is scoped to the agents root (`owncloud_sync.py` `sweep`), so `world/**`
is NOT ownership-gated — that asymmetry is what makes a cure possible at all.

Measured 2026-08-22 (zeta, own-cloud): `_owned_agents()` →
`['zeta']` with six other agent dirs present locally, every one a peer cache.
Local-vs-S3 id diff across all six: **`LOCAL_ONLY=0`** — so the stranding class
below is NOT a property of merely holding peer caches. It requires a session that
WRITES a peer-owned store, i.e. assistant-mode on a non-owning box.

**This is why a class-(b) store can be fully FIXED and still fail from one box.**
`agents/<agent>/experience.jsonl` has BOTH cures in place — `locked_rmw` at
`experience_write.py:506`, and a `force_fresh` in-cycle read via `_read_jsonl`
(`experience_write.py:164-168`) — and an add for a peer-owned agent from a
claimless box still cannot converge, because no fence can push an object the sync
layer declines to push. Read as a fence problem, it sends you to re-fix a writer
that is already correct; the symptom (`write_conflict`, identical on every retry)
looks exactly like a stale fence.

### `experience.jsonl` is PERMANENTLY disqualified from class (a)

Do not register a handler for it. `experience.py` (`cmd_archive_sweep`
phase 2) rewrites live as a strict subset —
`[r for r in live_items if r.get("id") not in archived_ids]` — which is
guard-1816@ayoai-mind's disqualifying signature exactly. A union handler would silently
resurrect every archived record at conflict time, on the box that lost the race,
and duplicate it against `experience-archive.jsonl`, which already holds it.

**What stands between a stale whole-file copy and this live file** (g-115-12657).
Nothing at write time: no handler, and `append-only-stub-guard.py` covers only
handler-owned stores and only when the working copy is smaller than HEAD. So the
only cover is detective, on the committed history: `store_regression_check.py`,
run by `iteration-push.sh` after its integrate step over every non-merge commit
since the last scan, flags a commit that drops young ids without archiving them,
brings archived ids back, rolls the raise-only counters backward, or shortens a
past journal day. It covers this index and the journal day files only. A removal
that takes a store out of git on purpose, under an ignore rule the tip commits, is
counted apart and not flagged (g-115-16885). Rules, replay numbers and limits:
`core/config/rationale/store-regression-check.md`.

### The spool cure has a location trap

"Spool it like the utilization sidecar" does not port. That spool
(`_utilization_store.spool_path`) is **machine-local and never pushed**; it works
only because every box runs its own flusher against a SHARED world store. A
claimless box's flusher cannot write `agents/<peer>/**` either, so a
machine-local spool reproduces the stranding one level down — the rows sit in a
file no owner can ever read. Any spool cure here must land where the writing box
may actually push (`world/**`, per the asymmetry above) and be drained by the
OWNING box.

## The trap this convention exists to prevent

**Sibling files are not the same class.** Of the six strategy files written by
the same code paths (`strategy_apply.py`, `meta_yaml.set_field`):

| Store | Class |
|---|---|
| `goal-selection-strategy.yaml` | **(a) merge-protected** |
| `reflection-strategy.yaml` | (b) fence-only |
| `evolution-strategy.yaml` | (b) fence-only |
| `aspiration-generation-strategy.yaml` | (b) fence-only |
| `encoding-strategy.yaml` | (b) fence-only |
| `skill-quality-strategy.yaml` | (b) fence-only |

One of six. Same writers, same directory, same shape — different protection,
decided purely by which basename someone remembered to register. So "we checked
the strategy files and they're fine" is never a valid inference: check the one
you are writing.

The same trap in its original form: `g-115-1899-b` assessed the **aspirations**
writers, found the fenced write sufficient, and concluded "no handler-level
`locked_rmw` or idempotency shim warranted." That conclusion is *correct for its
scope* — `aspirations.jsonl` is registered, class (a). It does not extend to
`meta/`, and nothing recorded the distinction, so it was read as general.

## Census: every bare-lock writer under `mind_api/src`, classified

67 `with file_locks.locked(...)` call sites across 23 files (measured
2026-07-28, Linux). **Enumerate by the LOCK CALL, not by a helper name** —
a first pass keyed on the per-module `_persist` helper found only the seven
`meta/` modules and missed `experience_write.py` and `wm_write.py` entirely,
because those take the lock inline.

**Read the per-row counts as LOCK SITES, not callers.** Every `meta/` module
holds its single bare lock inside one `_persist` helper, so its remediation cost
is ONE conversion however many callers that helper has; `experience_write.py` and
`wm_write.py` lock inline and pay per site. The first version of this table
reported 4-6 for three `meta/` modules by counting callers — the same
count-the-wrong-thing error the paragraph above warns about, made against this
table's own instruction. Corrected 2026-07-28 by the fresh-eyes pass on this file
(board `msg-20260728-185900-bravo-4796`).

| Module | Store(s) | Class |
|---|---|---|
| `changelog.py` | `changelog.jsonl` | (a) |
| `endpoints/aspirations_write.py` | `aspirations.jsonl`, `-archive.jsonl`, `-meta.json` | (a) |
| `endpoints/board_write.py` | the five board channels + `*-reads.jsonl` | (a) — but a ROTATED (a): the hygiene glob archives and drops their front slice, which is the removal path guard-1816@ayoai-mind disqualifies for a plain union. The cure chosen was to keep the registration and swap the handler, not to convert to `locked_rmw` (g-358-81). Under `board/`, `merge_handler_for` returns `merge_rotated_board_jsonl`, which removes a clean rotated-out front slice and otherwise unions. Why not `locked_rmw`: every box appends to these stores, so un-registering them brings back the both-diverged freeze the registration cured. A handler that drops only a slice the rotation already archived keeps the no-freeze property and closes the resurrection. |
| `world/pipeline_write.py` | `pipeline.jsonl`, `-archive.jsonl`, `-meta.json` | (a) |
| `world/tree_write.py` | `_tree.yaml`, `tree-debt.jsonl` | (a) |
| `world/pattern_signatures_write.py` | `pattern-signatures.jsonl` | (a) |
| `world/skill_relations.py` | `skill-relations.yaml` | (a) |
| `meta/spark_questions_write.py` | `spark-questions.jsonl` | (a) |
| `endpoints/experience_write.py` | `experience.jsonl`, `experience-archive.jsonl` | **(b) — FIXED** (6 of 7 sites; the 7th writes `experience-meta.json`, unfenced — see below) |
| `endpoints/wm_write.py` | `working-memory.yaml` | (b) by basename, **NOT a hazard — unfenced write path** (see below) |
| `meta/meta_yaml.py` | generic dotpath writer + 2 side effects | **(b) — FIXED** |
| `meta/meta_backpressure.py` | `backpressure.yaml` (all 6 `_persist` callers) | **RECLASSIFIED (b) -> (a) on 2026-07-31** (`merge_backpressure`). Was **(b) — FIXED** (5 mutating handlers; `status`/`cooldown_check` are read-only); that cure is RETAINED as redundant belt-and-braces — see the reclassification note below |
| `meta/meta_generations.py` | `strategy-generations.yaml` (all 4 callers) | **(a) — NO CURE NEEDED** (`merge_strategy_generations`); was listed (b) here, see correction below |
| `meta/meta_transfer.py` | `transfer/_index.yaml` (b), `reflection-` (b), `encoding-strategy.yaml` (b), **`goal-selection-strategy.yaml` (a)** | **MIXED — 3 FIXED, 1 correctly left bare** |
| `meta/meta_experiment.py` | `active-experiments.yaml`, `completed-experiments.yaml` | **(b) — FIXED** (both, 2 handlers) |
| `meta/strategy_apply.py` | `aspiration-generation-strategy.yaml` (b), **`goal-selection-strategy.yaml` (a)** | **MIXED — FIXED, routed per-basename at run time** |
| `meta/meta_dead_ends.py` | `dead-ends.jsonl` | **(b) — FIXED 2026-09-07 (g-115-4017)**, all 3 mutating handlers (`add`, `increment`, `review`); `check`/`read` are read-only and stay on `ensure_local`. Was the eighth site (see §4). Class re-confirmed at cure time on BOTH axes. **Two shapes its YAML siblings did not have** — see below |
| `meta/meta_impk.py` | `improvement-velocity.yaml` | **(a)** — `merge_improvement_velocity`; already carries the cure regardless. Its one apparent "bare lock" is a COMMENT describing the idiom it replaced, not a call — grep the executable line. |

#### Reclassification: `backpressure.yaml` (b) -> (a), 2026-07-31 (g-115-4310, alpha, Linux)

`f6d6bd7eb` (closing g-115-4253) registered `merge_backpressure`, moving this
basename across the split. `test_scope_write_classes_are_what_the_cure_assumed`
fired exactly as its docstring intends — "the signal to re-derive the cure, not
a silent behaviour change in production." Re-derived here so the next reader
inherits the decision rather than repeating it (guard-1816@ayoai-mind step 4):

- **The handler STAYS; the pin updates.** Unregistering it restores class (b)
  and re-opens the measured incident that motivated it — a fleet box could not
  integrate for 6.2 hours with 54 commits stranded behind
  `no ayoai-ledger handler for basename backpressure.yaml`.
- **The `locked_rmw` cure is RETAINED, not removed**, though class (a) no longer
  requires it. A reconciler now exists below the write, so a stale fence is no
  longer a permanent wedge and the cure is belt-and-braces rather than
  load-bearing. Stripping five handler conversions out of a store that has
  already stranded a box once is an unrequested behaviour change carrying real
  risk against no demanded benefit; the cost of keeping it is one extra refresh
  per write cycle.
- **The class change was a SIDE EFFECT, not a considered decision — and that is
  precisely why the pin exists.** g-115-4253 never mentions write classes,
  `locked_rmw`, or this convention; it asked for a *class-closing* remedy and
  explicitly warned "do not just add a third handler and close." The handler is
  sound on its own terms (its docstring carries the full guard-1816@ayoai-mind
  append-only-vs-draining-queue analysis), but its write-class consequence was
  invisible to the goal that produced it. A registry move nobody reasoned about
  still reaches this table, and only an executable assertion catches it.

#### Two corrections this table forced, both measured (g-115-3834, 2026-07-30, Linux)

**1. A per-module row cannot carry a class — three of these modules are MIXED.**
The rows above used to give one class per module. `meta_transfer` writes four
paths through one `_persist` and `strategy_apply` drives two through one loop,
and in BOTH cases the paths straddle the split: `goal-selection-strategy.yaml`
is merge-protected while its same-directory, near-identically-named siblings are
fence-only. `meta_generations` was listed (b) on the stated grounds that its
`_persist` is "byte-identical in shape" to the fence-only ones — it is, and it is
class (a) anyway. Shape-similarity is precisely the inference `guard-1733@ayoai-mind`
forbids; registration is by BASENAME. Run the one lookup per PATH, never per
module, per directory, or per sibling.

**2. "Remediation cost is ONE conversion however many callers" is FALSE for the
`meta/` modules — it is one per CALLER.** The paragraph above (correctly, for its
own question) says to read the per-row counts as lock sites rather than callers.
That is right about how many *locks* exist and wrong about how much *work* the
cure is, and the two got conflated. Every `meta/` `_persist(ctx, path, data)`
receives `data` **already computed by its caller, outside the lock** — so
converting the helper alone cannot satisfy `locked_rmw`'s contract, which
requires the READ and the MODIFY to re-run inside the cycle on every attempt.
The read has to move to each call site. Measured: `meta_backpressure` is one
lock site and **five** handler conversions.

**3. A conflict-retry cure is not complete when the STORE is correct.**
`locked_rmw` re-runs the whole cycle, so anything else the cycle touches runs
again too. Two hazards the mechanical conversion introduces, both invisible to a
store-level assertion:

- **Non-idempotent side effects.** `meta_backpressure.evolution_check`'s cycle
  calls `_evolution_rollback`, which restores a file, appends a world stream,
  posts to the board, and **emails a human**. Wrapping it naively sends the
  email twice per conflict (measured: fired 2×). Cache the executed record per
  monitor and replay it on later attempts.
- **Hoisted accumulators.** Response lists built outside the cycle (`check`'s
  `rollback_actions` / `graduated` / `audit_only_skipped`) gain one duplicate set
  per retry while the persisted store stays correct, because each attempt
  re-reads fresh. A duplicated rollback is indistinguishable from a real one to
  every downstream consumer. Build them inside the cycle and return them.

**4. This table is a POPULATION, and a goal that inherits it inherits its
omissions.** g-115-3834 was titled "7 un-cured sites"; re-deriving the
population from the tree rather than from that list found an **eighth**
(`meta_dead_ends.py`, now g-115-4017). The module was in this table, correctly
classified (b), and simply never carried into the goal's target list. An
enumeration that under-counts reads exactly like a complete one — `guard-1715@ayoai-mind`:
read the COUNT, not the word "all". So re-derive from the tree before trusting
any remediation list built from this table, including one built from the
corrected table above. The probe is cheap:

```bash
grep -rn 'with file_locks\.locked(' mind_api/src --include=*.py
```

and note it also matches PROSE — `meta_impk`'s only "bare lock" is a comment
describing the idiom it replaced. Read the executable line before counting it.

Regression-guarded by `core/scripts/tests/test_meta_write_class_conflict_retry.py`
(stub backend; each invariant proven RED under reversion, including the
mixed-class routing in both directions).

#### The eighth site's cure, and the two shapes it added (2026-09-07, g-115-4017)

`meta_dead_ends.py` is now FIXED. It is the first **JSONL** module in this
family — its siblings are all YAML — so the force_fresh seam is
`_read_jsonl(path, force_fresh=True)` rather than `_read_yaml`. Two things it
carried that none of the seven before it did, both worth recognising elsewhere:

1. **The read was outside the lock ENTIRELY, not merely un-refreshed.**
   `increment` and `review` read at module scope and handed the mutated list to
   a `_persist` that locked only the WRITE. That is a strictly wider lost-update
   window than a bare in-lock read, and it is invisible to a write-time
   assertion because such code still writes under a lock. Proven by mutation:
   hoisting the read back out turns the read-time test RED with
   `increment READ with no lock held ([False])`.

2. **An id DERIVED from the read was stamped onto retry-visible state.**
   `add` allocated `_next_id(records)` onto the request payload `item`, which
   outlives the cycle — so a retry saw `"id" in item`, SKIPPED re-allocation,
   and re-wrote the id computed from the pre-conflict snapshot. This is
   `guard-5322@ayoai-mind` (a CAS fence proves no lost update, never that a DERIVED value
   is unique) meeting constraint 3 above (hoisted accumulators). It is a real
   duplicate, not a theoretical one: the mutation proof reverting `dict(item)`
   to `item` lands **`['de-001', 'de-002', 'de-002']`** — our record colliding
   with the peer's. The cure rebuilds BOTH `rec` and `outcome` per attempt.

**What was NOT changed, deliberately.** `history.snapshot` and
`changelog.append` sit inside the cycle and are non-idempotent: an absorbed
conflict leaves one extra pre-write snapshot and one extra `edit` changelog line
per retry, for a single landed write. That is inherited verbatim from the cured
siblings (`meta_backpressure._persist_unlocked` has the same two calls in the
same position), so it is a property of the shared pattern rather than of this
module, and a module-local divergence would break the uniformity `guard-1733@ayoai-mind`
asks the next reader to rely on. Recorded here rather than silently accepted.

`meta_yaml.py` is FIXED: `set_field`/`append_item` (g-115-3177) and
`_create_backpressure_monitor`/`_trigger_generation_transition` (g-115-3295).
Its `_persist` is retained but has **no callers** — treat a new call to any
bare-lock `_persist` on a class-(b) store as a defect.

**Exposure is not uniform across class (b)** — but the original basis for that
claim was wrong, and the correction is worth more than the ranking. This
paragraph used to say `experience.jsonl` and `working-memory.yaml` are per-AGENT
paths, so contention "needs the same agent live on two boxes — real (transplant,
multi-box fleets) but rarer." **Falsified** (g-115-3783): that is not the
trigger. Staleness is per-object AND per-box (rb-2639@ayoai-mind/rb-3280@ayoai-mind), and every box
mirrors every agent's files, so ANY cross-box write to a file stales the
OBSERVER's mirror — routine traffic in a ≥5-box fleet, not an edge case.
Measured: alpha's `experience.jsonl` read [DRIFT] on a fleet box during ordinary work,
with no transplant and no dual-live agent, and it wedged on EIGHT consecutive
write attempts before an external `refresh()` cured it in 0.7s. Rank remediation
by how many distinct writers a store has, not by call-site count — but do not
discount a per-agent path as low-exposure.

### The classifier is necessary but NOT sufficient (g-115-3719)

`merge_handler_for(path) → None` puts a store in class (b). It does **not** by
itself put the store in the class-(b) *hazard*. The wedge requires BOTH:

1. **no merge handler** (the classifier above), AND
2. **the writer goes through the fenced backend path** — `get_backend()`
   `.append_jsonl_record` / `.atomic_write` / `_atomic_write_with_fallback`,
   which is what takes the If-Match token.

A store written with a raw `open()` + `os.replace` never issues a fenced PUT, so
it has **no fence to go stale** and `ConflictError` cannot be raised on that
path. Wrapping such a writer in `locked_rmw` retries an exception the path
cannot produce, and falsely implies the store participates in the backend
conflict path.

Two stores in the table above are exactly that shape, and both are deliberate:

| Store | Writer | Why it is not converted |
|---|---|---|
| `working-memory.yaml` | `wm_write._write_wm` | Documented raw local write, audited 2026-06-02: per-agent single-writer (the DDB runner claim pins the agent to one box), hot path (RMW many times per iteration), and tier-model integrity — it reaches S3 via the own-cloud SWEEP, which carries its own conflict handling. Its real race (stale-lock-steal) already has a purpose-built cure: the `update_count` CAS retry in `_fileops.py` (g-115-1394). |
| `experience-meta.json` | `experience_write.meta_update` + `_update_meta` | Raw `json.load` + raw tmp/`os.replace`; a recomputable sidecar, not primary state. |

So: **check the write path, not just the basename registration.** The
grep in "How to classify a store" answers question 1 only. Question 2 is
`grep -n 'get_backend\|_atomic_write_with_fallback' <module>` — and note the
answer can be a docstring rather than a call, so read the executable line.

Both non-conversions are pinned by `test_scope_*` in
`core/scripts/tests/test_experience_conflict_retry.py`, which fail if either
writer ever joins the fenced path — the signal to convert it *then*, rather than
a claim that it never should be.

The class-(a) rows are safe **because they are registered**, not because their
writers are careful — every one of them uses the identical bare-lock pattern.
Registering a store is therefore an alternative cure to rewriting its writers,
and often the cheaper one.

**But registration is only valid for an APPEND-ONLY store.** A merge handler
reconciles two versions commutatively, so it can only ever produce the UNION of
what the two sides hold. If the store has a path that REMOVES records, a
concurrent removal and a stale peer mirror union back to the pre-removal state —
the merge resurrects exactly what the removal deleted, and does it silently,
reporting success.

That decided the cure for `experience.jsonl` (g-115-3719). Registration was the
cheaper option and was evaluated first, as the goal asked. It was rejected on
evidence: `archive_sweep` phase 2 rewrites live as
`[r for r in live_items if r.get("id") not in archived_ids]` — a removal. A
union-by-id handler would restore archived records to live while the archive also
holds them, which `_check_no_duplicate_id` treats as a corrupt state. So the
writers were converted to `locked_rmw` instead.

**Two corrections to the paragraph above, both measured (g-115-4357, 2026-09-05).**
It said the resurrected duplicate makes "every subsequent experience-add fail".
`add(ctx)` calls `_check_no_duplicate_id(items, rec["id"], archive)`, which raises
for **that one id**, not for every add — and that id was ALREADY blocked by its
ARCHIVE membership before any resurrection, so resurrection adds no new add-path
failure. (`_uniquify_id`, the auto-suffix path, is reached only from
`archive_goal(ctx)`.) The harm is real but sits elsewhere: archived records
re-enter LIVE and are served as current by retrieval, journal rotation stops
binding, and an `experience-archive` `set_field` edit is silently REVERTED —
undetected data loss, the worst of the three.

#### The GIT lane routed the same three basenames to a union, and why that is now consistent

This section refuses registration for `experience.jsonl` and
`experience-archive.jsonl`. Independently, `.gitattributes` routes those two plus
`journal.jsonl` to the `merge=ayoai-ledger` git driver, which until 2026-09-05
applied `_union_dict_list(key_fields=("id",))` — **precisely the union refused
here**. That was not an oversight; it rested on a written premise, stated twice in
`.gitattributes`, that unioning "by record/counter rather than by line" avoids
resurrection. Reproduced against the real driver, that premise is FALSE: id-keying
changes what counts as a DUPLICATE, never whether a ONE-SIDED record SURVIVES.
All three basenames resurrected.

The driver is now base-aware (`_three_way_id_merge`): keep a record iff it is on
BOTH sides OR absent from the base, so a record the base holds and one side has
dropped is DELETED rather than restored. An empty `%O` degrades exactly to the old
union, which is the add/add shape the union was always right about.

**The asymmetry that lets the two lanes differ legitimately — and it is a
CONTRACT difference, not a judgement call.** `merge_handler_for` is
`Optional[Callable[[bytes, bytes], bytes]]`, called `handler(body, remote_bytes)`
— **two** arguments, no base, and this convention already records that for the
mirror "no base exists, and none can" (history is per-box; the mirror needs both
machines to compute identical bytes). Git ALWAYS supplies `%O`. So the base-aware
cure is available to the git driver and structurally unavailable to a registered
`_HANDLERS` entry. Registration stays REFUSED for these stores. Anyone tempted to
port `_three_way_id_merge` into `coordination_merge` should stop at the arity.

**Scope the safety claim to the arm, never to "the git lane"** (measured
2026-09-06 while closing g-115-4357, as the Q2 negative check on that very fix).
`merge_bytes` has FOUR dispatch arms and the arity asymmetry above is not a clean
lane boundary, because arm 3 calls `merge_handler_for` **from inside the git
driver**:

| arm | basenames | base-aware? |
|---|---|---|
| 1 `_JSONL_ID_UNION` | `experience.jsonl`, `experience-archive.jsonl`, `journal.jsonl` | YES (g-115-4357) |
| 2 `_COUNTER_JSON` | counter files | n/a — monotone combine, resurrection is not the shape |
| 3 `cm.merge_handler_for(pathname)` → `handler(ours, theirs)` | every registered `_HANDLERS` store reached through git, incl. `reasoning-bank.jsonl` and `guardrails.jsonl` (`coordination_merge.py`, both commented "union by record id") | **NO — and here the base EXISTS** |
| 4 `_validated_text_merge` | everything else | YES |

Since 2026-12-22 arm 4 has a fallback of its own (g-378-19573): three documents an agent's
scripts keep rewriting are merged by field where git's text merge gives no sound result. It
reads the base to tell an edit from an old value, and never reads an absence as a removal
(`_merge_by_field` names what that costs).

Arm 3 is the residual: git hands the driver a real `%O` and the 2-arg handler
contract discards it, so the id-keyed union those two stores get through git is
base-blind for the same reason arm 1's was — and *not* for the mirror's reason,
which is that no base exists at all. The mirror's constraint is structural; arm
3's is a signature that predates anyone needing a base. So the arity is a correct
stop sign for porting `_three_way_id_merge` INTO `coordination_merge`, and NOT a
reason arm 3 must stay base-blind. Whether to widen the handler contract (an
optional third parameter, defaulted, so mirror callers are unaffected) is a
separate decision with its own blast radius across every `_HANDLERS` entry — it
was deliberately left out of g-115-4357's scope rather than overlooked. Until it
is made, do not read arm 1's fix as covering the lane.

The general test, before reaching for the cheaper cure: **does any writer of this
store delete, filter, OR MUTATE records?** If yes, registration is not merely more
expensive to reason about — it is wrong. If no (a pure append log such as
`changelog.jsonl` or a board channel), registration is the better cure.

**"or MUTATE" was added 2026-08-09 (g-115-5457) — the test previously asked only
about removal, and that omission silently passes two of the four stores it was
applied to.** `merge_append_only_jsonl` dedups by SERIALIZED LINE and its
docstring is explicit that records must be immutable ("two non-identical lines
are distinct events"). So an in-place edit is not a milder version of a delete —
it is a *different* corruption with the same cure-invalidating force: the two
sides hold two versions of one logical record, the union keeps BOTH, and the
store now has two records for one id, each missing the other's edit. Removal
resurrects; mutation duplicates. A reader applying the removal-only test to a
store whose only hazard is mutation gets a clean answer and ships a regression.
(The journal.jsonl triage in `coordination_merge.py` had already found both legs
independently and called them "(1)" and "(2)"; this line lifts that into the
general test so it is not rediscovered per-store.)

#### Measured application: the five per-agent stores (g-115-5457, 2026-08-09, alpha worker Body, `uname -r` 6.8.0-136-generic)

The goal proposed registering five per-agent JSONL stores, noting they "are all
APPEND-ONLY by contract" and that registering them "may be a small, low-risk
change". Reading every writer disqualified **four of five** — a fourth
independent reproduction of this convention's "the lookup-only predicate
overstates the work" finding, and the first where the overstatement came from the
*append-only* claim rather than from machine-locality.

| store | verdict | disqualifying writer |
|---|---|---|
| `session/desync-warnings.jsonl` | **REGISTERED** (`merge_append_only_jsonl`) | none — 3 writers, all pure appends |
| `session/execution-diary.jsonl` | refused — REMOVAL | `execution-diary.py cmd_trim`, wired in `iteration-close.sh` `do_productivity_check`, every iteration |
| `insights.jsonl` | refused — MUTATION | `insights-read.sh --mark-processed` sets `processed=True` on every entry and rewrites |
| `experience.jsonl` | refused — REMOVAL | `archive_sweep` phase 2 filter (already recorded above) |
| `experience-archive.jsonl` | refused — MUTATION | `experience_write.set_field` targets the archive when the id lives there |

Three things worth carrying beyond the table:

- **Two of the four were caught only by the MUTATION leg** added above. Under the
  previous removal-only test both would have registered clean.
- **The store that most needs the cure is the one that cannot have it.**
  `execution-diary.jsonl`'s trim is itself a backend-bypassing
  `open(tmp,"w")`+`os.replace` with `ensure_ascii=False` — i.e. it *causes* the
  byte divergence that strands the fence — and that same trim is what forbids
  registering the handler that would heal it. Its cure has to be a different
  shape (route the trim through the backend), not this one.
- **`locked_rmw` does not cure this wedge**, so the two `experience` stores are
  not covered by being "(b) — FIXED" in the census above. That cure retries a
  conflict; this failure is a fence that can never match, so the retry loops.
  Both facts are true at once and the table's "FIXED" is scoped to the first.

The `insights.jsonl` basename collision with
`agents/<a>/.history/snapshots/insights.jsonl` was checked and is **not** a
hazard: `.history` is in `_EXCLUDE_DIRS`, so the snapshot is machine-local and no
handler can reach it. Note which leg answered that — the **directory prune**, not
the basename policy. `_is_machine_local` alone returns `False` there and would
have reported a collision hazard that does not exist, which is the same one-leg
trap this convention documents above, firing in the opposite direction (a false
POSITIVE rather than a false negative).

### Registration is not a cure if the HANDLER itself can lose data (g-115-5294, 2026-08-08, alpha worker Body, `uname -r` 6.8.0-136-generic)

Everything above decides whether a store may be *registered*. This applies
AFTER registration: a class-(a) store is only ever as safe as its handler, and a
handler that picks a whole sub-document by LWW drops every key the loser held
alone. `team-state.yaml` is registered and passes both axes of the table above —
and `_merge_strategic_focus` (`coordination_merge.py`) was losing
one-sided keys the whole time. So "class (a)" answers *whether* a reconciler
runs below the write, never *whether it conserves*.

**The cure, and why its two halves are ONE change.** The merge half is a
loser-first overlay — `out = dict(lose)` then `out.update(win)` — so every key
the winner carries still wins (including an explicit `None`) while a key absent
from the winner survives from the loser. The writer half stamps
`strategic_focus.set_at` inside `team-state.py`'s `strategic_focus` branch
when a `strategic_focus.*` field is written and the write does not set `set_at`
itself. Fixing only the merge leaves a real amendment losing to a stale
peer, because nothing bumped the field the ordering reads; fixing only the writer
makes the winner correct and still discards the loser's one-sided keys. Neither
half is sufficient, which is why they share one suite
(`core/scripts/tests/test_strategic_focus_merge_and_stamp.py`) and one
coupling assertion that fails if EITHER is reverted.

**The bump must cover the LWW-RESOLVED fields and NO OTHERS (g-115-8292,
2026-08-29).** This clause read "whenever ANY `strategic_focus.*` field is
written" until then, and that breadth was itself a defect, because one of the
five schema keys is not LWW-resolved at all: `_merge_strategic_focus` UNIONS
`acknowledged_by` after the winner overlay, so its value never depends on which
side won the `set_at` pick. Acknowledging a directive is therefore not an
amendment, and bumping on it falsified the very ordering the g-115-5294 cure
installed — measured first-person 2026-08-29T14:32:34 (`history.py diff`): one
`--field strategic_focus.acknowledged_by --operation append` moved `set_at`
02:50:03 → 14:32:34 while `set_by` stayed the owner's name, erasing 11.7h of directive
age and handing the ACKER a stamp newer than the OWNER's real one. Since the
merge resolves `primary` by that stamp, an ack from any box could then overwrite
a peer's genuinely newer owner directive — and acking is the correct, expected
response to a directive, so the field was corrupted by agents doing exactly the
right thing (three peers had already bumped it before the defect was seen).

The generalisation for any store adopting this pattern: **a same-mutation
timestamp bump belongs on exactly the fields whose merge outcome READS that
timestamp.** Enumerate the handler's per-key rules first — a key resolved by
union, by max, or by any rule independent of the ordering stamp must be exempt,
or normal writes to it silently forge the ordering for every other key.

**Write it as an ALLOWLIST, never a denylist**, and this is the half worth
carrying to any other store, because both shapes pass every test you would
think to write today. The landed form names the content subfields that DO bump
(`primary` / `rationale` / `set_by`, plus a whole-map `strategic_focus` write)
and bumps on nothing else. A denylist — bump everything EXCEPT
`acknowledged_by` — is behaviourally identical **on today's five-key schema**
and silently wrong on tomorrow's: a future subfield that the handler unions,
maxes, or otherwise resolves independently of the stamp would default to
BUMPING and reintroduce this exact defect, with no test failing. Under the
allowlist a new subfield defaults to NOT bumping, and the asymmetry decides it:
the cost of not bumping is a fall back to the `_canon` content tiebreak (mild),
while the cost of bumping is directive loss.

This was settled by measurement, not preference. Two Bodies of one agent fixed
g-115-8292 concurrently on 2026-08-29 (a claim-overwrite collision) and landed
the two shapes independently — denylist and allowlist. The allowlist was kept
for the reason above and the denylist discarded.

A whole-map `--field strategic_focus` write bumps under both shapes, and should:
`_set_nested` REPLACES the sub-document, so even a payload carrying nothing but
`acknowledged_by` DELETES `primary`/`rationale`/`set_by`/`set_at`. A draft that
exempted it by key-set was caught by a regression test failing with a bare
`KeyError: 'set_at'` — worth knowing before anyone "simplifies" the whole-map
branch back out.

**Both writer copies carry the predicate, and BOTH must be under test.**
`core/scripts/team-state.py` is the mirror; `mind_api/src/world/team_state_write.py`
is the LIVE path, because `team-state-update.sh` is daemon-only. guard-2323@ayoai-mind is
recorded against this very block for exactly that reason — the g-115-5294 bump
originally landed CLI-side only and was inert for as long as nobody looked. The
CLI arm alone is NOT sufficient coverage: measured 2026-08-29, reverting only
the daemon copy to the unconditional bump left every CLI test GREEN. The suite
therefore carries a daemon arm and a CLI/daemon parity matrix that asserts both
copies return the same verdict per field AND that the expected verdict is still
what the matrix claims (so it cannot go vacuous by both copies ceasing to bump).
Note `test_daemon_cli_mirror_parity.py` does not cover this: it asserts
`EMPTY_STATE` field-sets, not writer behaviour.

**The general test is NOT "does the handler union one-sided keys".** Two cure
shapes are both valid, and demanding the wrong one produces false findings. A
third applies to a DERIVED key, which a union-backfill alone leaves wrong:

| shape | example | conserves because |
|---|---|---|
| enumerate every schema key | `merge_team_state` overrides all 5 merge-worthy top-level keys after its LWW base | no named key's fate depends on which side won; only opaque/future keys ride along, deliberately |
| union-backfill the key set | `_merge_goal` / `_merge_aspiration_record` loop `sorted(set(a) | set(b))` | a key absent from the base is taken from whichever side has it |
| re-derive a DERIVED key | `_merge_aspiration_record` `progress`, via the writer's own `derive_progress` (g-306-532) | the value is a function of fields merged from BOTH sides, so no single side's copy describes the merged record |

`_merge_strategic_focus` did NEITHER — its 5 schema keys were neither enumerated
nor unioned — which is the actual defect signature. So the question to ask of any
handler is: **for every key in the schema, is there a rule whose outcome does not
depend on which side won the base-pick?**

**Population, measured not asserted.** Nine LWW-base sites in
`coordination_merge.py`; re-derive rather than trusting that number:

```bash
grep -n 'out = dict(win)\|out = dict(lose)' core/scripts/coordination_merge.py
```

Three carry a union-backfill (`_merge_aspiration_record` g-115-4163, `_merge_goal`
g-115-5017, and this one) — so this is a RECURRING class with two prior cures at
other sites, not a one-off. I audited exactly two of the remaining six:
`merge_team_state` conserves by enumeration (so the child fix above is the
complete fix for this path, not a partial one) and `merge_team_state_shard`
whole-snapshot LWW is deliberate and documented. **The other five are unaudited by
me** — do not read the count above as five defects, and do not read it as five
non-defects either.

**Two corrections to g-115-5294's own record, both measured.** It locates
`_merge_strategic_focus` at L782-790 (actually L800-826 — line numbers had
drifted, so grep for the symbol rather than editing from the cited range), and it
states the amendment "currently wins by being longer". It does not: `_canon`
orders **lexicographically, not by length**, so on an exact `set_at` tie the
winner is whichever canonical form sorts higher — measured, a 63-char document
beat a 101-char one. That error is not cosmetic; it made the first two versions
of this cure's own coupling test set up the *opposite* of the adverse case they
claimed, and pass vacuously.

**WHAT AN AMENDER MUST DO ABOUT IT — the tiebreak is not a corner case, it is the
merge rule whenever the LWW key is COARSER THAN THE EDIT CADENCE** (`rb-6977@ayoai-mind`;
third instance g-115-5171, bravo). The correction above explains the
mechanism; this is the operating procedure.

- **Where it binds.** Two prior instances had a FROZEN timestamp by house style
  (forged-skills `triggers`, g-115-3638; `strategic_focus` text, rb-6977@ayoai-mind) — an
  amender who bumped the stamp escaped it. The `_tree.yaml` per-node case is
  STRUCTURAL and offers no such escape: `_classify_tree_field` is TOTAL and
  defaults to BASE, BASE rides the newer-`last_updated` LWW base, and a node's
  `last_updated` is DATE-granular by contract (g-001-67; g-115-1683 deliberately
  does not bump it on a field poke). Two same-day edits therefore can NEVER be
  ordered by recency, so `_order_by_ts` falls to the content tiebreak **every
  time**. Ask of any store: is my LWW key coarser than how often this field is
  edited? If yes, you are always in the tiebreak.
- **Simulate the tie before you append.** The comparison is
  `_canon(va) >= _canon(vb)` — lexicographic, and it decides at the FIRST
  DIVERGENT CHARACTER. Run both candidate strings through `_canon` and compare
  them yourself; do not reason about it from length or from which edit came
  later. (`guard-1703@ayoai-mind` — never rely on this tiebreak to preserve an amendment.)
- **The remedy is the leading character.** Because the append's first divergent
  character decides, a **space-led** append sorts BELOW the pre-amendment text
  and is silently reverted by the next peer merge, while a **newline-led** append
  sorts above and survives. Lead the appended block with a newline.
- **Why this is written as a hazard rather than a preference.** The loss is
  SILENT and it is invisible to the amender: two prior amenders of the same field
  were exposed unknowingly, and the revert happens on a peer's merge, not on the
  amending box. There is no local signal to notice.

**Verified vs not.** Mutation matrix: baseline 11/11; restoring `out = dict(win)`
kills `test_loser_only_key_survives`; removing the stamp bump kills
`test_writing_primary_bumps_set_at` AND the coupling test. Writer-side tests run
as subprocesses with `STORAGE_BACKEND=local` pinned explicitly (guard-955@ayoai-mind). NOT
verified: no two-box live convergence run — the handler is exercised against
fixtures, so the argument that both machines emit identical bytes rests on the
commutativity tests, not on observation.

### Decision: tree-node `.md` — the BASE IS ABSENT, and that decides the shape (g-115-6954, 2026-08-21, echo, `uname -r` 6.8.0-137-generic)

> **LANDED — tree-node `.md` is now class (a), not class (b) (g-115-7071,
> 2026-08-22, echo).** Candidate (d) below is implemented as
> `coordination_merge.merge_tree_node_md`, dispatched by a sixth path-pattern
> branch in `merge_handler_for`, with the shared core extracted to
> `core/scripts/_section_merge.py` so the hyphen-named journal merge driver and
> this handler hold ONE copy. The analysis below is the decision record and
> stands as written; read this box for what actually ships.
>
> Two things the implementation added that the decision did not anticipate:
>
> 1. **A canonical argument order is REQUIRED for commutativity, and the naive
>    handler does not have it.** `merge_sections` emits ours-then-theirs, so with
>    the base absent every section is an addition and output order follows the
>    CALLER's arguments — `merge(a,b)` and `merge(b,a)` keep identical content but
>    differ byte-for-byte. Two boxes see opposite `(ours, theirs)` by construction,
>    so each writes a different byte string for the same logical merge: different
>    hashes, perpetual mirror divergence, on a file the merge just reported success
>    for. The handler now sorts the two SIDES into a canonical order first. Note
>    this is the exact failure the "mirror requires identical bytes" argument above
>    predicts, and it was still missed at first — the pin that claimed to enforce
>    commutativity compared `sorted(out.split())`, a token multiset blind to
>    ordering, so it passed against a non-commutative handler.
> 2. **The resurrection residual is DEMONSTRATED, not assumed** — pinned by
>    `test_KNOWN_RESIDUAL_a_deliberate_section_eviction_resurrects`, with detection
>    tracked by **g-115-7176** (sibling of g-115-4357, which covers the same
>    resurrection class for `ayoai-ledger`'s id-union over experience/journal).
>
> Pins: `core/scripts/tests/test_tree_node_md_merge.py`, 12 tests, each
> mutation-validated (drop the conflicts refusal → 1 F; drop the decode guard →
> 1 F; drop the canonical order → 2 F; widen dispatch to a catch-all → 3 F).
> **Still NOT verified:** no two-box live convergence run — same caveat the
> paragraph above this section records for the other handlers.
>
> **Hook lane (g-115-8029, 2026-09-15, bravo):** the union is the right lane
> only when the remote MOVED since this box's baseline. `sync_file` (the PostToolUse
> push and `--file`) passed NO baseline to `_sync_one`, so every push of an object S3
> already held was forced into the base-less union, and every in-place edit was
> refused as a same-heading divergence — 7 of 8 Edit-tool writes to one node, 54 of
> 111 hook pushes on one box since 09-04 — while the 120 s sweep, which passes the
> baseline, landed each one two minutes later through the fenced `mirror_put`.
> `sync_file` now passes the manifest baseline and classifies as the sweep does:
> remote-at-baseline takes the fenced put, both-moved still unions, a stale local
> skips, no manifest entry degrades to the old lane. Pins:
> `core/scripts/tests/test_sync_file_baseline_fast_path_g115_8029.py`.
>
> **Base (g-115-10044, 2026-11-21, alpha worker Body):** the "no base exists, and
> none can" measurement below is SUPERSEDED. A per-box base IS admissible, and the
> handler now merges three-way against one whenever it is proven; the base-less
> union stays the fallback. Read "The base, re-examined" at the end of this section
> for the decision, the convergence argument and what stays unverified.

**1,555 live nodes** under `world/knowledge/tree/` are unregistered, so every one
is class (b): a both-diverged 412 freezes it permanently with no operator step.
Measured cost of that freeze on one node — `vinheim-revenue-economics.md`, on the
owner's stated top revenue priority — 516 sweeps frozen, this box reading 35,959
stale bytes against an authoritative 42,201, missing an entire measurement-correction
section. Detection worked; nothing cured it.

**The deciding measurement is that no base exists, and none can.** The contract is
`merge_handler_for(path) -> Optional[Callable[[bytes, bytes], bytes]]`
(`coordination_merge.py`), called as `handler(body, remote_bytes)`
(`owncloud_backend.py` `_merge_reconcile_put`) — **two** arguments. `.history` holds 111,264 files but
**ZERO** snapshots for tree-node `.md` (positive control: 1,555 live nodes; the 5,229
files under `.history/knowledge/tree/` are all `_tree.yaml`) — as measured 2026-08-21.
Re-measured 2026-09-15 (g-115-10044): `.history/snapshots/knowledge/tree/` now
holds 15,020 snapshot files under 32 tree-node `.md/` directories (14,997 written by the
own-cloud sync's `_snapshot_before_pull`, oldest 2026-08-18), beside 291 index snapshots —
so the ZERO no longer holds, but every one is still PER-BOX, which is the disqualifying
property, so the verdict below stands as written. And a recovered base
would not help even if it existed: history is **per-box**, and the mirror requires both
machines to independently compute *identical bytes*. Git converges on one commit; the
mirror does not. A per-box base is disqualifying by construction, not merely awkward.
**(SUPERSEDED, g-115-10044: the write path never has two machines compute one merge and
compare; see "The base, re-examined" below.)**

**What that costs the surviving candidate.** Base-free section-union cannot distinguish
"ours ADDED section B" from "remote DELETED section B" — it resurrects, which is
guard-3645@ayoai-mind's evicted-section hazard, and not hypothetical here: read-cap work trims
nodes deliberately.

**But resurrection does not favour the status quo, and this is easy to get backwards.**
Under the freeze this box keeps reading its stale local copy — *which still contains B*.
So resurrection leaves this box's view of B unchanged while it GAINS every other section
that landed remotely. Against the freeze specifically, section-union is a strict
improvement on the axis actually measured. Resurrection is a real defect of the
candidate that needs its own detection, not a reason to keep freezing.

**Losing candidates, and why each loses for a DIFFERENT reason:**

| candidate | verdict | why |
|---|---|---|
| (a) whole-file LWW on front-matter `last_updated` | REJECTED | **The same-date two-section case.** Two agents appending *different* sections on the same date produce equal `last_updated`; LWW picks one whole file and the loser's section is lost entirely. The tie-break is also lexicographic, not by length (see the `_canon` correction above), so which file survives is arbitrary. |
| (b) front-matter LWW + body **line**-union | REJECTED | Not for (a)'s reason. rb-3683@ayoai-mind: line-level auto-merge on markdown can DROP an interleaved section body while KEEPING its heading — silent corruption *inside* a section. |
| (c) status quo (freeze + hand-union) | REJECTED as the DEFAULT, retained as the RESIDUAL | Narrows from "every concurrent edit freezes" to "same-heading divergence freezes", which is the only case where freezing is the right answer. |
| (d) section-union by `## heading` | **SURVIVES** — and LANDED in g-115-7071 (see the box above; not landed in g-115-6954 itself) | Section-granular: a section is wholly present or wholly absent, never half-merged. That granularity is the entire distinction from (b). Wins the same-date case outright, because the two sections have different headings. |

**Why (d) is cheap:** the pure core already exists and needs no new merge logic —
`core/scripts/git-merge-journal-md.py::merge_sections`, the same relationship
`ayoai-ledger` has to this file's handlers. Shape as specified here, and as
shipped in g-115-7071 — except that the real handler also sorts the two sides
into a canonical order before this call, without which it is not commutative
(see the LANDED box above), and it decodes STRICTLY so an undecodable side
refuses rather than being read as empty:

```python
merged, conflicts = merge_sections(b"", ours, theirs)   # b"" == the absent base
if conflicts:            # REFUSE -> backend keeps its safe-freeze for this path
    return None
return merged
```

It must **NEVER** write git conflict markers into a knowledge node — that is the
`.jsonl` marker-corruption class applied to prose.

**Precondition landed with this decision (g-115-6954):** two defects in that core, both
live for weeks. `split_sections` reattaches a trailing blank line to the *preceding*
block, so raw block-list comparison found byte-identical content unequal whenever the two
sides' *neighbouring* sections differed — a spurious conflict in the normal cross-box
case; fixed at all three raw-comparison sites by comparing `_join(...)`, the form the
conflict emitter and final assembly already use. Separately the both-sides branch never
consulted `base_map` at all, so **any** one-sided section edit conflicted even when the
other side was provably unchanged since base; fixed with standard 3-way semantics. The
second was found by a control whose expected value the author got *wrong* — the failure
is what surfaced it.

**BLOCKING CONSTRAINT ON (d), found by the fresh-eyes pass on this very change and
NOT predicted — the recommended shape does not converge as-is.** `merge_sections` is
content-commutative but **NOT byte-commutative for UNTIMED headings**. `_sort_index`
returns `(1, 0)` for every heading without a leading `HH:MM`, and the stable sort then
preserves INSERTION order, which is ours-first-then-theirs-only. Swapping the arguments
swaps that order. Measured:

```
base="", ours="## Alpha\n1\n\n## Beta\n2\n", theirs="## Gamma\n3\n"
  fwd: ## Alpha / ## Beta / ## Gamma   md5 47e36a69
  rev: ## Gamma / ## Alpha / ## Beta   md5 0b5f8504     <- SAME content, DIFFERENT bytes
```

Timed sections are byte-identical (md5 `ce8e825f` both ways) — which is why the daily
journal, whose headings are `## HH:MM`, has never hit this. **Tree-node headings are
prose and therefore almost always untimed**, so this fires on exactly the population
(d) was recommended for. Two boxes would each emit a different byte sequence for the
same merge and the mirror would re-diverge on the next compare — the failure this whole
decision exists to prevent. The implementation (g-115-7071) MUST impose a TOTAL order on
untimed headings (lexicographic by heading text is the obvious candidate) before (d) can
be registered; content-commutativity alone is NOT sufficient for a mirror handler, and a
merge that "works" in every content test can still fail to converge.

**Verified vs not.** VERIFIED: content-commutativity on clean merges (5 cases, both
argument orders — equal line multisets, which is what that test actually asserts);
BYTE-determinism for TIMED headings only, REFUTED for untimed (above); the absent-base
measurement above with its positive control;
the handler signature read from source, not inferred; `merge_sections` matrix 7/7 with
four conservative controls (genuine divergence still conflicts, deliberate deletion still
honoured, repeated heading not collapsed, disjoint append both kept); the driver's own
suite 23/23. **NOT VERIFIED:** no two-box live convergence run for tree nodes — the
commutativity argument rests on fixtures, not observation; and the resurrection *rate* is
unmeasured, since nothing counts how often a node section is deliberately evicted
fleet-wide.

### The base, re-examined (g-115-10044, 2026-11-21, alpha worker Body, `uname -r` 6.8.0-142-generic)

**Decision: a per-box base IS admissible, and it is built.** The sentence above that
ruled it out ("the mirror requires both machines to independently compute *identical
bytes*. Git converges on one commit; the mirror does not") describes a comparison the
write path never makes. A both-diverged merge is computed ONCE, at the box holding the
unpushed edit (`merge_put` -> `_merge_reconcile_put`), and the result is PUT fenced
(`If-Match`) on the S3 version it was merged against. The other box never recomputes
it: it PULLS the merged object. S3's version history is linear, which is what the fence
buys, so the mirror converges on one lineage as git does. What the canonical side order
(guard-907@ayoai-mind) protects is the narrower case of two boxes merging the SAME pair, which the
412 retry and the identity-skip lane (merge equals remote, no PUT) lean on. The based
merge keeps it: its three-way decisions are symmetric in the two sides, so the same sort
makes it byte-commutative too (pinned, and measured on real bytes below).

**What the base is.** The bytes this box last reconciled with the store: exactly the
bytes the sync manifest's baseline md5 names, which is git's merge base seen from one
box. `OwnCloudBackend._capture_merge_base` keeps them when a baseline is stamped (every
backend put, merged put and pull); `owncloud_sync` keeps them when the sweep itself stamps,
and backfills at most 200 per sweep for baselines that predate the feature. One blob per
path, named `<md5>.base`, in a machine-local directory under the runtime dir
(`owncloud-merge-base/`, outside every synced root): 37.5 MB for this box's 2,911 nodes.
A reader re-hashes the bytes against the md5 that names them, so a missing, stale, torn or
tampered blob reads as "no base".

**Who pulls, when, and what happens when both boxes edit before either pulls.**

1. A and B hold V0, the version both last reconciled. A edits one section, B another.
2. A's push finds S3 at A's baseline: the fenced fast path (g-115-8029), S3 = A1, no merge.
3. B's push finds local != baseline AND S3 != baseline (both moved). B merges (B1, A1)
   against V0: each section changed on one side only, so both edits survive with no
   conflict. The merged bytes M go to S3 fenced on A1's ETag and to B's mirror, and B's
   baseline and snapshot become M. If a third write lands between B's GET and PUT the
   fence 412s, and the loop re-GETs the REMOTE and merges the SAME body against the SAME
   base (pinned: `test_a_412_mid_merge_remerges_the_same_body_against_the_same_base`).
4. A pulls M on its next sweep tick (local equals baseline and S3 moved: the stale-pull
   lane) or its next read (`refresh`). Two ticks end to end: tick 1 on the box that held
   the unpushed edit, tick 2 on the other. A's baseline and snapshot become M.
5. Both edit again before either pulls: the first to push takes the fast path and the
   second merges against its OWN last-reconciled bytes, as in 3. Every merge advances the
   S3 version, every baseline moves to bytes S3 held, and a merge equal to the remote
   writes nothing, so there is no echo and no cycle.

**What a wrong base costs, bounded.** The one wrong answer a three-way merge cannot detect
for itself is a base NEWER than the bytes being merged: it reads a peer's edit as already
in the base and keeps the older text. Three proofs keep it out, all in
`OwnCloudBackend._merge_base_for`: the handler says it takes a base; the manifest baseline
md5 names a snapshot whose bytes hash to it; and the mirror file is still byte-equal to the
content the caller read and is pushing. It is resolved ONCE by `merge_put`, never inside
the retry loop. A base OLDER than the last reconciliation (a stamp that failed to advance,
which is fail-open by design) shows the merge more differences than there are: the result
is a refusal, which is today's freeze, or today's resurrection of an evicted section. The
one exception is a local re-add, byte for byte, of a section a peer deleted before the
stale point: it reads as an unedited copy and is dropped. No path writes conflict markers
into a node: a conflict still returns None and the backend raises its REFUSED freeze.

**Front matter only one side changed (g-378-15409).** With a base, that block is taken as
the side wrote it (any key; the text between it and the first heading must still match), so a provenance chain a writer archived out of `last_update_trigger` is
not handed back by an unchanged same-day copy. Before this, the date tie-break ran first and
restored it. Both sides changing the block still goes to the provenance rules (the loser's
`source` is demoted; a chain the winner still carries stays), and so does every base-less
lane, where an archived entry cannot be told from one the peer never had.

**Lanes that never use a base**, and so keep the base-less union and the resurrection
residual (guard-3645@ayoai-mind; detection stays g-115-7176): the four `_put` paths into
`_merge_reconcile_put` (their `body` comes from a read inside a lock hold, with no proof it
matches a baseline), a node with no snapshot or whose snapshot does not hash to its
baseline, and every lane that carries no baseline (`pushed_merged`, `nobaseline_merged`,
`multipart_merged`). The handler contract stays `(bytes, bytes)`: a handler that does not
set `takes_base` is called exactly as before (no basename-registered handler sets it,
pinned), and `base=None` is byte-identical to the union described in this section.

**Measured (read-only over this box's 2,911 tree nodes; counts only).** The HEAD handler and
the changed one, base-less, gave identical digests on three probe shapes for every node
(0 of 2,911 lines differ). With the node as its own base, the self-merge equals the
base-less self-merge in 2,911 of 2,911. Eviction shape (a peer drops one section, this box
appends a new one; 1,642 nodes with three or more sections): the based merge honored the
eviction and kept the append, in both argument orders, byte for byte, 1,642 of 1,642; the
base-less control resurrected the evicted section 1,642 of 1,642. Disjoint edits (the first
section edited on one side, the last on the other; 1,922 nodes with two or more sections):
the based merge was clean and byte-commutative 1,922 of 1,922, and the base-less control
refused 1,922 of 1,922. Pins: `test_tree_node_md_merge.py` (37; its base section flips
guard-6585@ayoai-mind's one-sided refusal), `test_tree_node_merge_base_g115_10044.py` (15, the snapshot
store), `test_tree_node_merge_base_two_box_g115_10044.py` (12, two boxes on moto, each
positive test paired with a snapshot-less twin) and the flipped
`test_sync_file_baseline_fast_path_g115_8029.py`. Mutation proof: 16 single-site sabotages
(handler ignores the base, canonical order removed, marker off, base never resolved, capture
removed at the stamp, md5 proof removed, equality guard removed, retry drops the base,
pre-filter removed, backfill hash check removed, backfill cap removed, one-blob rule removed,
per-path directory removed, both sweep hooks removed, idempotence removed), each restored
byte-identical, 16 of 16 killed, every control blind.

**The resurrection residual, re-measured.** With a snapshot, a deliberate section eviction
stands in the both-diverged lane (two-box test, with and without the snapshot as paired
controls: the section is absent with it and present without it).
`test_KNOWN_RESIDUAL_a_deliberate_section_eviction_resurrects` still pins the base-less
behavior, and its docstring now scopes it to the lanes above. g-115-7176 keeps the detection
of what those lanes still resurrect; g-115-7744 (the front-matter preamble branch, landed)
and g-115-8677 are not this change.

**NOT VERIFIED.** A live two-box convergence run on real hosts. A committed handler is
dormant until the daemon restarts (rb-2952@ayoai-mind), and each box must run this code to capture and
use snapshots, so the measurement needs the change deployed and both daemons restarted. It is
the one open outcome on g-115-10044. A mixed fleet is safe meanwhile: a box without the
change never captures or passes a base, so its merges stay base-less, and a box with it
uses a base only when it holds a proven snapshot.

## The required pattern for a class-(b) writer

```python
def _cycle():
    data = _read_yaml(path, force_fresh=True)   # INSIDE the cycle — see below
    ...mutate data...
    _persist_unlocked(ctx, path, data)          # NOT _persist: locks aren't reentrant

file_locks.locked_rmw(path, _cycle)
```

Three separable invariants, each of which must be pinned independently:

1. **`force_fresh=True`** — re-takes the If-Match fence per attempt. Retrying
   against the same stale token conflicts identically forever.
2. **`locked_rmw`** — so a conflict retries at all.
3. **the read is INSIDE the cycle** — otherwise the retry re-applies a mutation
   computed from a pre-conflict snapshot, and the unlocked-RMW lost-update
   window stays open.

Read-only work that does not touch the RMW target (computing a baseline from a
different file, building a snapshot from other files) belongs OUTSIDE the cycle,
to keep the locked section small.

`file_locks.locked` is a plain `threading.Lock` and is **not reentrant** —
calling `_persist` (which takes the lock) from inside `locked_rmw` deadlocks the
daemon thread. That is why `_persist_unlocked` exists.

### Known residual: exhaustion is silent in the non-fatal side-effect writers

`_create_backpressure_monitor` and `_trigger_generation_transition` are each
wrapped in `except Exception: pass` (they are side effects and must not fail the
caller's write — a deliberate, pre-existing contract). Adding `locked_rmw` fixed
the wedge, but when the retries EXHAUST, the conflict is still swallowed: the
monitor is never created, or the generation never transitions, and nothing
records it.

Note the direction of that trade. Before the retry, these failed on the FIRST
conflict, so a wedge was total and eventually noticeable by absence. Now
transient conflicts are absorbed and the ONLY remaining failure is the
persistent one — the case most worth knowing about — and it is the case that
stays invisible. Anyone hardening these should keep the non-fatal contract and
make exhaustion *observable* (a counter or stderr line distinguishing "conflict
retries exhausted" from the other swallowed exceptions) rather than convert it
to a raise. The same `except Exception: pass` shape appears in the sibling
bare-lock modules in the table above; assume the same hole until checked.

## Testing a class-(b) writer

**A green suite proves nothing here.** Under `STORAGE_BACKEND=local`,
`conflict_error` is the empty tuple and `locked_rmw` degrades to a transparent
single pass, so all three invariants above can be reverted with the suite still
green — which is exactly why the original defect survived. Use the stub-backend
pattern in `core/scripts/tests/test_meta_yaml_conflict_retry.py` (the reference
suite) and **mutation-proof each invariant**: revert it, watch the test go red.

Assertion points that actually discriminate:

- invariant 1 → `backend.refresh_calls >= 2` on a retry (separates "re-read the
  local mirror" from "force-pull and re-fence").
- invariant 2 → the flaky-write call count reaches 2.
- invariant 3 → the lock is held **at READ time**. Asserting at *write* time
  does not work: a read hoisted out of the cycle still writes under the lock, so
  a write-time assertion passes the very revert it is meant to catch.

### Decision: `world/audit-reports/operator-verdict-seen.json` — class (b), fence NOT handler (g-115-10526, 2026-09-21, zeta, `uname -r` 6.8.0-139-generic, own-cloud)

Recorded per guard-1816@ayoai-mind step 4, at the REGISTRATION moment rather than at a
later audit — the store was created 2026-09-21T14:47 by `operator-verdict-pull.sh`
(g-370-58) and is still single-writer, which is the cheap moment to choose.

**The store.** `{"created": iso, "seen": {"<task>|<recipe>|<verdict>": "<firstSeen iso>"}, "updated": iso}`
— the dedup ledger that stops the operator-verdict pull re-posting a standing
verdict every cadence. Dedup is on the VERDICT IDENTITY, not the audit record,
because the operator re-publishes its full verdict set every run by design.

**Why not a merge handler, despite the obvious appeal of a key-union.** A union
on `seen` looks perfectly commutative and is the first thing a reader reaches
for. It is disqualified by guard-1816@ayoai-mind step 2: `save_ledger`
(`world/scripts/operator_verdict_pull.py:114`) evicts oldest-first past
`MAX_LEDGER_ENTRIES = 500` [2026-09-24, g-115-10526: FIRST-in-dict-order, which
after the writer's `sort_keys` round-trip is alphabetical, not oldest; see Built
below. The removal path, and so this disqualification, stand either way], so
the store HAS a removal path and emits a strict
subset of what it read. A union handler would silently resurrect every key the
evicting writer just dropped, at conflict time, on the box that lost the race —
and because eviction is oldest-first [2026-09-24, g-115-10526: first-in-dict-order,
per the bracket above; the conclusion holds for any order], the resurrected keys are
precisely the ones the cap exists to shed.

**Why the risk is not academic.** The sibling file in the same directory,
`world/audit-reports/alert-sweep-seen-backlog.json`, sat both-diverged for 10+
consecutive sweeps on this box (board `msg-20260920-232526-owncloud-sync-3176`)
and did not self-heal. `merge_handler_for` returns None for BOTH `.json`
ledgers: branch 9 covers `world/audit-reports/*.jsonl`, and neither `.json` is
in `_HANDLERS`. The wedge class fires here on real files.

**The suppression direction is the one that matters.** g-370-58's own contract
says "a PROD-VERIFIED recipe that later turns FAILED re-announces, which is the
transition that must never be suppressed." A lost race that leaves this box
holding a peer's superset marks verdicts seen that this box never posted. The
noisy direction (duplicate posts) is survivable; that one is not.

**Class, honestly stated.** Class (b) is the DECISION, not yet a measured
finding: guard-7204@ayoai-mind is explicit that a None from `merge_handler_for` does not
establish class (b) — the tell is the sweep's own verdict for the path
(`diverged_skipped` / `merge_na_unregistered` = (b); an error line naming
`union-merge-push` / `ConflictError` = (a)). No live wedge existed on this path
at decision time (local and authoritative md5 matched), so no sweep verdict was
available to read. Re-read one when a wedge next appears rather than inheriting
this line.

**The cure, and what is NOT yet measured.** The prescribed cure is
`locked_rmw` + an in-cycle `force_fresh` read, so a retry re-applies the stamp
on top of the peer's landed version instead of unioning it away. The writer
currently reads at `main()` and writes ~65 lines later with no fence and no
re-read. Per guard-1719@ayoai-mind the DIAGNOSIS above is measured and this REMEDY half is
not: the conversion is a real change across the CLI/daemon boundary
(`mind_api/src/file_locks.locked_rmw` is daemon-side; `core/scripts/_fileops.py`
exposes `acquire_lock` and `_rmw_with_conflict_retry` but no public
`locked_rmw` [2026-09-24: true of the NAME only; `_fileops.locked_modify_json`
is that composition, already public; see Built below]), and it needs the
stub-backend mutation proofs the "Testing a class-(b) writer" section above
requires. Filed as its own goal rather than inlined.

#### Built (g-115-10526, 2026-09-24, alpha worker Body, `uname -r` 6.8.0-139-generic, own-cloud)

**Route: NEITHER of the two named above.** `_fileops.locked_modify_json` (added
by g-357-41 for the close-review verdict ledger) already IS the composition: it
takes `<path>.lock` through `acquire_lock`, runs refresh -> read -> modifier ->
write as ONE cycle, and hands that cycle to `_rmw_with_conflict_retry`. On
own-cloud the refresh records the ETag that `_put` then sends as `If-Match`, so
all three invariants hold without a second hand-rolled copy of them. Importing
the daemon `file_locks.locked_rmw` would add a per-process thread lock and its
hold telemetry, neither of which a single-threaded CLI uses, on top of the same
`acquire_lock`.

**What changed in the writer.**
- `save_ledger(path, stamps)` takes a DELTA (the verdicts THIS run posted
  successfully) and applies it with `setdefault` to the ledger as read INSIDE
  the cycle; eviction runs inside the same cycle. The snapshot `main()` reads for
  its dedup decision is never written back. Writing it was both the lost update
  and the resurrection.
- The board posts stay outside the cycle (guard-1965@ayoai-mind): a conflict re-runs the
  cycle, and a post is not idempotent.
- A failed post is simply never stamped, so the ledger only ever holds verdicts
  that reached the board, which is the direction that must not fail.
- An unparseable ledger: the primitive parses before the modifier runs, so the
  pre-fix heal (rebuild from this run's posts) is kept explicitly through
  `locked_write_json`, which snapshots the bad bytes to `.history` first and
  writes under the same fence.
- No `_SNAPSHOT_BLACKLIST` entry, decided rather than defaulted (guard-2415@ayoai-mind): the
  file is ~670 B, written once per g-370-58 cadence (`interval_hours` 4) plus any
  manual `--apply` run, snapshots are capped at 500, and they are the recovery
  layer the heal relies on.

**Mutation-proven** on copies only (guard-6701@ayoai-mind), with a stub backend that models
the own-cloud fence: `refresh` records the ETag, `atomic_write` 412s when the
remote moved, and a scripted peer PUT lands right after the writer's FIRST read.
Suite: `world/scripts/tests/test_operator_verdict_ledger_fence.py`, 9/9 green on
the fix. `P` rows revert one line of a COPY of `_fileops.locked_modify_json`,
loaded as `sys.modules["_fileops"]` ahead of pytest; `W` rows revert a copy of
the writer; `M1` registers a handler for this basename in a COPY of
`coordination_merge`, loaded the same way.

| Mutant | Reverts | Result |
|---|---|---|
| W0 | the literal pre-fix writer file | 8/9 red |
| W1, P1 | force-fresh | 6 red: the same 412 repeats until the retries exhaust |
| W2, P2 | the conflict retry | 5 red: the first 412 escapes |
| W3, P3 | the read inside the cycle | 6 red: read-time lock assertion `[False, ...]`, the peer's stamp erased, 499 stale keys resurrected |
| W4 | eviction | 2 red: 501 keys |
| W5 | stamping only successful posts | 1 red: a FAILED verdict stamped without its post |
| W6 | the unparseable heal | 1 red |
| M1 | the absence of a merge handler | 1 red: a handler is registered for the basename |

W3/P3 is the row to remember: **no conflict fires at all** (one PUT attempt).
The stale view was read before the fence was taken, so the fence certifies it.
Only the read-time assertion and the behavioural assertions see that revert,
which is why invariant 3 is asserted at READ time.

**Live, on the real backend.** An in-process `save_ledger(path, {})` (stamps
empty, so no board post) moved the store-of-record version d67edff0... ->
5ccc96f7..., `backend-cat.sh head --exit-on-drift` returned rc=0 `[match]`, and a
`.history` snapshot of the 669 B pre-write version appeared: the snapshot the raw
write never took.

**NOT fixed, stated so nobody infers otherwise.**
- Duplicate posts remain possible. The dedup decision still reads outside the
  lock, and a fence proves no lost update, never uniqueness (guard-5322@ayoai-mind). That is
  the survivable direction.
- Eviction order. `list(seen)[:n]` evicts the FIRST keys in dict order; the file
  is written `sort_keys=True`, so after a round-trip that is alphabetical by
  `<task>|<recipe>|<verdict>`, not oldest-first as the pre-fix comment claimed.
  Kept as-is (the goal said preserve). It has never run: 7 of 500 entries on
  2026-09-24 (guard-4294@ayoai-mind).
- The fence cures a wedge only on a box that WRITES this file (guard-6190@ayoai-mind), which
  means every box that runs the pull with `--apply`.

#### Transition dedup (g-370-68, 2026-09-28, alpha worker Body, `uname -r` 6.8.0-142-generic, own-cloud)

**A second removal path, and a second reason no handler may be registered.** The key
format is unchanged, but the ledger now holds ONE key per recipe, its LAST-ANNOUNCED
verdict: a stamp retires the recipe's other verdict key inside the same fenced cycle.
The membership design it replaced announced each verdict value at most once per
recipe, so FAILED -> PROD-VERIFIED -> FAILED suppressed the second FAILED, the
direction "The suppression direction" above says must never fail. A key-union
handler would now also resurrect the retired key, leaving the recipe with two
verdicts and re-arming exactly that suppression.

**Stamp order is decided in the cycle** (guard-5322@ayoai-mind). A stamp older than an
announcement the ledger already holds for the recipe is dropped, not applied, and an
applied stamp REPLACES the recipe's key, so its value is the latest announcement (the
`setdefault` above kept the first). Tests: `world/scripts/tests/test_operator_verdict_transitions.py`,
mutation-proven on copies: the pre-change writer and one-rule reverts of retirement,
the stale-stamp drop, the later-stamp read of a two-key legacy recipe, and
newest-completion-decides each turn at least one test red.

### Decision: `world/cost-snapshot.json` — class (a), whole-file newest-wins handler (g-115-8742, 2026-10-20, alpha worker Body, hostname desktop-host, `uname -r` 3.4.10-87d57229.x86_64)

Recorded per guard-1816@ayoai-mind step 4, at the registration. Before it, `merge_handler_for`
returned `None` for this path (96 handlers registered, 97 after), so the sweep
froze it on every both-diverged pass: 539 consecutive sweeps on 2026-09-02 (a
CRLF/LF split ALONE — the same reading in two line endings), 300+ on 2026-09-22,
and 1,633 on 2026-10-17..19 (store 04:43:24 against local 12:00:17), per the
g-115-8742 record. The latest was cleared by a hand-run fenced `mirror_put` at
2026-10-19T19:25:38.

**The store, writers read per rb-245@ayoai-mind.** One JSON object: `generated_at` (naive
UTC, second precision) plus the reading it stamps. Two producers write it,
`world/scripts/cost-snapshot-refresh.py` and `world/scripts/daily-cost-report.sh`,
and both do `open(dest, "w")` + `json.dump(snap, fh, indent=1)` on the WHOLE
object, which they build through the one shared `build_snapshot()` (g-326-500).
Neither reads the file back to modify it. A grep of `cost-snapshot` across
`world/scripts` (`*.sh`, `*.py`, `*.cmd`) and `core/` finds no third write site.

**Why newest-wins and not a union.** guard-1816@ayoai-mind step 2 asks whether the store has
a removal path a union would resurrect. This store has nothing to union: it is
one point-in-time reading, so the newest reading IS the state, and the older one
is superseded rather than missing a record. Every writer describes the SAME
subject and the object carries no per-box field, so rb-9872@ayoai-mind's mis-keyed-snapshot
hazard (a per-box subject read as one) does not arise. The refresh gate reads
staleness from the in-file `generated_at` (`snapshot_age_hours`), never from
mtime, so writing the winner cannot switch the stale trigger off (guard-1871@ayoai-mind).

**The handler.** `merge_cost_snapshot` compares the two `generated_at` values
(`_newer`: fixed-width ISO, so lexical order is chronological) and returns the
winner's OWN bytes verbatim. A side that is empty, torn, not an object, or has no
`generated_at` sorts oldest. An equal stamp, the pure CRLF/LF case included,
falls to a raw-byte compare: a function of content, never of role (guard-907@ayoai-mind),
so both boxes land on the same bytes. Tests:
`core/scripts/tests/test_coordination_merge_cost_snapshot.py` (including a sweep
level arm where removing the registration restores the `diverged_skipped`
freeze) and a dedicated builder in the commutativity property test; eight
injected mutants each turn the suite red.

**NOT fixed, stated so nobody infers otherwise.**
- A handler committed to the registry is dormant on a box until that box's daemon
  restarts (rb-2952@ayoai-mind), so until then it does not resolve a path already frozen
  there: the existing hand repair is unchanged.
- The writers still emit CRLF on Windows and LF elsewhere. The handler makes the
  difference harmless; it does not remove it.
- `generated_at` is each producer's own wall clock. A fast clock can win with an
  older real reading, for at most the skew, on a snapshot refreshed on a cadence.

### Decision: `world/readings/strategic-scan-world-snapshot.json` — class (a), whole-file newest-wins handler (g-115-10714, 2026-10-27, zeta, `uname -r` 6.8.0-142-generic)

Recorded per guard-1816@ayoai-mind step 4, at the registration (98 handlers before, 99 after).
One JSON object: `computed_at` (naive UTC, second precision) plus the world-scoped
strategic-scan readings it stamps. One producer writes it, `strategic_scan_world.py`
(through `strategic-scan-world.sh ensure`), and it rebuilds the WHOLE object inside a
`_fileops.locked_modify_json` cycle, so the writer already reads inside the fence and
keeps a peer's snapshot that is not older than its own. A grep of
`strategic-scan-world-snapshot` across `core/`, `.claude/`, `mind_api/` and the world
scripts finds no second write site (read 2026-10-27).

**Why newest-wins and not a union.** The cost-snapshot reasoning applies unchanged: one
point-in-time reading of one subject, no per-box field, nothing to union and no removal
path to resurrect. Freshness is read from the in-file `computed_at` against
`strategic_scan.hours_cadence`, never from mtime, so writing the winner cannot extend a
window (guard-1871@ayoai-mind).

**The handler.** `merge_strategic_scan_world_snapshot` is kept as its own pair beside
`merge_cost_snapshot` so the pinned cost handler stays untouched: newest `computed_at`
wins, the winner's OWN bytes are returned, an empty, torn or non-object side sorts oldest,
and an equal stamp falls to the raw-byte compare (guard-907@ayoai-mind). Tests:
`core/scripts/tests/test_coordination_merge_strategic_scan_world_snapshot.py`. Design and
hazards: `core/config/rationale/strategic-scan-world-snapshot.md`.

**NOT fixed.** A handler committed to the registry is dormant on a box until its daemon
restarts (rb-2952@ayoai-mind). `computed_at` is the producer's own wall clock; the reader refuses a
stamp dated more than five minutes ahead and otherwise lets a fast clock win for at most
the skew.

### Decision: `world/readings/intake-pressure.json` — class (a), the same newest-wins handler (owner directive 2026-10-28, alpha assistant session, `uname -r` 3.4.10-87d57229.x86_64)

Recorded per guard-1816@ayoai-mind step 4, at the registration (99 handlers before, 100 after). One
JSON object: `computed_at` (naive UTC, second precision) plus one reading of the world
queue's depth in days, the intake-pressure state the candidate tier acts on
(`world/conventions/goal-intake-management.md` §3a). One producer writes it,
`intake_pressure.publish` (through `intake-pressure-tick.sh` → `intake_pressure.py
ensure`): the WHOLE object inside a `_fileops.locked_modify_json` cycle that keeps a
peer's reading not older than its own, with `locked_write_json` only to replace a file
that is not JSON. A grep of `intake-pressure` across `core/`, `.claude/` and `mind_api/`
finds no second write site (read 2026-10-28).

**Why newest-wins.** The strategic-scan reasoning applies unchanged: one point-in-time
reading of one subject, no per-box field (`computed_by` is provenance, not a subject, so
rb-9872@ayoai-mind does not arise), nothing to union and no removal path to resurrect. Freshness is
read from the in-file `computed_at` against `candidate_tier.pressure.recompute_hours` and
`stale_after_hours`, never from mtime (guard-1871@ayoai-mind).

**The handler.** `merge_strategic_scan_world_snapshot` is registered for the second
basename instead of a third copy of the same function: its tests already pin the
commutativity (guard-907@ayoai-mind), the torn-side ordering and the BOM read, and
`core/scripts/tests/test_intake_pressure.py` pins this registration.

**NOT fixed.** Dormant on a box until its daemon restarts (rb-2952@ayoai-mind), like every
registration. A fast clock can win for at most the skew; a stamp more than five minutes
ahead reads as invalid, and an invalid reading reads as `normal` (I1, fail open).

### Decision: `agents/<name>/program-alignment-features.jsonl` — class (a), line-union handler (item 517, 2026-12-25)

Recorded at creation, per step 4 of the rule that the `commons-lane-ledger.jsonl` decision cites, so the store never existed unclassified. It is training data for a later small model that would judge Program alignment; nothing reads it yet.

**Schema.** One row per `program-alignment-record.py` verdict that is not `--dry-run`, written after the board post and the streak writes: `{ts, agent, goal_id, aligned, note, program_sha, program_chars, sidecar, sidecar_ts, top_score, top_5}`. `aligned` and `note` are the model's label. `program_sha` (the first 16 hex characters of the sha256 of `world/program.md`, under the 41-character rule) and `program_chars` name the Program the verdict was judged against, and are null when that file is unreadable. `sidecar` is the state of the scorer's verdict sidecar (`agents/<name>/session/scorer-verdict.json`): `matched` when its top pick is this goal, else `other_goal`, `absent` or `unreadable`; `top_score` and `top_5` are copied only when it is `matched`. Goal title and category are not copied: they join by `goal_id`. `note` is checked whole and then capped at 1,000 characters, and a note holding a key-shaped token or a 41-character hex run is set to null and named in `withheld`. `(goal_id, sidecar_ts or ts)` is the key a rerun checks so it never writes a row twice.

**Writers enumerated.** One, `program-alignment-record.py` `log_features`, one `_judgment_log.append` (`_fileops.locked_append_jsonl_many`) call per verdict, in `main` after the JSON is printed. Its reads are in-process, never through the injected runner. It is fail-open: a failed write is one stderr line and changes neither the script's output, its writes nor its exit code (always 0). Nothing rotates, prunes or rewrites a row and no store-hygiene entry names it, so a line-union cannot resurrect a removed row. `core/scripts/tests/test_program_alignment_features.py` pins the handler, that premise, and that the writer's bytes are `_dump_jsonl`'s.

**Snapshot blacklist.** Exact entry under the agent kind (`_fileops._SNAPSHOT_BLACKLIST`, `history.md`), added with the writer, as for `commons-lane-ledger.jsonl`: the file IS its own history, and each locked append would otherwise snapshot the whole file, up to `DEFAULT_SNAPSHOT_CAP` copies. A row is about 0.5 KB plus the note, 0.56 KB for an 80-character note (measured on a fixture with a five-goal `top_5`). About 280 verdicts a month (inference: 830 selections over `check_interval_goals: 3`) is about 0.2 MB a month across the fleet.

**NOT fixed.** Dormant on a box until its daemon restarts, like `commons-lane-ledger.jsonl`. Nothing caps the object. No later outcome scores a verdict yet.

### Decision: `world/readings/burn-meter.jsonl` — class (b), fence NOT handler (owner directive 2026-10-28, alpha assistant session, `uname -r` 3.4.10-87d57229.x86_64)

Recorded per guard-1816@ayoai-mind step 4, at creation. Append-only JSONL, one row per UTC day: the
burn meter of `intake_pressure.py`, the daily queue report the completion digest shows.
One producer writes it, `intake_pressure.record_day` (through `intake-pressure-tick.sh` →
`intake_pressure.py ensure`, and only when that box's measurement wins the publish), with
`_fileops.locked_append_jsonl_with_allocator`: the store is refreshed and read INSIDE the
locked cycle, and the builder refuses a date that already has a row (`_DayRecorded`), so a
conflict retry re-reads and stops instead of appending twice. Nothing rotates or prunes it
(about 365 rows a year), so it has no removal path. A grep of `burn-meter` across `core/`,
`.claude/` and `mind_api/` finds no second write site (read 2026-10-28).

**Why the fence and not a union handler.** Both cures are open to an append-only store
(guard-1816@ayoai-mind), but this writer needs the in-cycle fresh read anyway: one row per day is a
decision taken on what the store already holds, not a blind append. A line-union handler
would add a second path that never takes that decision, since a conflict reconciled below
the writer can keep two rows of one date. The reader (`burn_report`) keeps a day's earliest
row, so a duplicate that got past both would still count once.
`core/scripts/tests/test_intake_pressure.py` pins the class (no handler) and the in-lock
check, including through the real own-cloud backend under moto.

**NOT fixed.** Filings need `created_at`, which the compact read drops, so the row reads the
FULL live queue (40.7 MB, about 1.8 s, measured 2026-10-28), once a day, on the box that
publishes the day's first measurement. A day on which no box publishes one (pressure off, or
no loop box ticking) has no row: the report shows the gap and calls the newest row stale
past 36 h.

### Decision: `agents/<name>/curator-gate-features.jsonl` — class (a), line-union handler (item 516, 2026-12-25)

Recorded at creation, per step 4 of the rule that the `commons-lane-ledger.jsonl` decision cites, so the store never existed unclassified. It is training data for a later small model that would score insights for the curator gate; nothing reads it yet.

**Schema.** One row per `curator-gate.py` run that scored an insight and was not `--dry-run` (exit 0, 1 or 3; a bad argument, exit 2, logs nothing): `{ts, agent, goal_id, goal_title, category, node, insight_chars, insight_sha, insight, coverage, specificity, actionability, weight_set, score, threshold, verdict, demoted_ok}`. The three scores are the model's labels; `weight_set`, `score`, `threshold` and `verdict` are the gate's arithmetic on them, and `demoted_ok` says whether a reject's demotion to the overflow queue landed (null on a pass). `insight` is checked whole and then capped at 2,000 characters, `goal_title` at 300, and a field holding a key-shaped token or a 41-character hex run is set to null and named in `withheld`. `insight_sha` is the first 16 hex characters of the insight's sha256, under that rule. `(goal_id, node, insight_sha)` is the key a rerun checks so it never writes a row twice. The node's text is not copied: a later reader joins it by key and `ts`.

**Writers enumerated.** One, `curator-gate.py` `log_features`, one `_judgment_log.append` (`_fileops.locked_append_jsonl_many`) call per scored run, in `main` after the JSON is printed (`gate()`, which the tests call with an injected appender, never logs). It is fail-open: a failed write is one stderr line and changes neither the script's output, its demotion nor its exit code. Nothing rotates, prunes or rewrites a row and no store-hygiene entry names it, so a line-union cannot resurrect a removed row. `core/scripts/tests/test_curator_gate_features.py` pins the handler, that premise, and that the writer's bytes are `_dump_jsonl`'s.

**Snapshot blacklist.** Exact entry under the agent kind (`_fileops._SNAPSHOT_BLACKLIST`, `history.md`), added with the writer, as for `commons-lane-ledger.jsonl`: the file IS its own history, and each locked append would otherwise snapshot the whole file, up to `DEFAULT_SNAPSHOT_CAP` copies. A row is about 0.45 KB plus the insight: 1.05 KB for a 600-character insight and 2.45 KB at the 2,000-character cap (measured on a fixture). At most 768 scored insights a month (inference: the non-routine closes) is at most about 1.9 MB a month across the fleet.

**NOT fixed.** Dormant on a box until its daemon restarts, like `commons-lane-ledger.jsonl`. Nothing caps the object.

### Decision: the six `world/readings/*.md` dated-entry ledgers — class (a), base-less tail-append union (g-115-13304, 2026-11-02, alpha, `uname -r` 6.8.0-142-generic)

Recorded per guard-1816@ayoai-mind step 4. `completion-report-coverage-readings`, `felt-sense-readings`,
`fresh-eyes-shard-readings`, `replay-instrument-readings`, `run-full-suite-baselines` and
`strategic-scan-readings` are evidence ledgers every agent appends to. g-115-10047 moved them
from `core/config` to `world/readings` on 2026-10-22 and the git `merge=ayoai-append-ledger`
routing went with them, so under own-cloud they were class (b) with no handler: four
specimens in seven days (10-25 alpha+echo, 10-28 echo+bravo, 10-29 zeta+foxtrot, 10-31
alpha+echo), the first one 65 sweeps and about 2 h of stale reads on one box.

**Writers enumerated (read 2026-11-02).** Each is a skill telling an agent to append an entry:
`aspirations-strategic-scan`, `felt-sense-checkin`, `fresh-eyes-review`, `replay`,
`agent-completion-report` and the `run-full-suite-after-deep-code` rule. No script writes any
of the six (the only other mentions of their names are the old `core/config/...` paths in the
promotion and seed exclusion lists), and `core/config/store-hygiene.yaml` names no path under
`world/readings`. So no writer removes an entry, which is what lets a base-less union stand
(guard-1816@ayoai-mind). An agent can still edit an entry in place (a `[CORRECTED ...]` note, a finalised stamp): that is the shape
the handler refuses.

**Why a handler and not the fence.** The writers are agent Edits with no `locked_*` cycle to
compose, so the class (b) cure has nothing to attach to. The handler is the equivalent of what
git did: `git-merge-append-ledger.py` stands the longest shared LINE prefix in for the base on
add/add, and `merge_readings_ledger` (`core/scripts/_readings_ledger_merge.py`) does the
same.

**Why not the `###`-keyed section union the goal proposed.** The six do not share a shape
(measured 2026-11-02): fresh-eyes-shard and replay-instrument open entries at `## ` with `### `
sub-sections (401 of fresh-eyes' 428 `### ` lines are undated sub-headings repeated in every
entry), felt-sense mixes `## ` and `### ` openers, strategic-scan mixes dated `### ` and `## `,
run-full-suite-baselines uses `### `, and completion-report-coverage has no heading (dated
top-level bullets). An entry opens at a heading or top-level bullet carrying an ISO date.

**What it does and refuses.** Both tails are whole new entries: the prefix, then the union of
the entries oldest opener first (date and ten-minute bucket, then text), every entry followed by
one blank line. Byte-identical entries collapse, so a second sweep over an already-merged store
converges. It returns None (safe-freeze, the status quo) for: an undecodable side; a tail that
does not open at an entry (an existing entry was extended); the same opener with a different
body; and two entries sharing at least half their long body lines and at least two (one entry in
two versions, which is zeta's 2026-10-29 shape: the heading's time fields changed, so a
heading-keyed union would emit the section twice). The 50% line sits clear of the data:
distinct neighbouring entries top out at 24% over 1,000+ pairs, and a flat "any shared long
line" rule refused 34% and 46% of real pairs in two ledgers before it was changed.

**Evidence.** All 1,068 adjacent entry pairs of the six live ledgers on this box merge to the
expected bytes (the shared prefix plus the two entries in stamp order), byte-commutatively and
stable on re-merge; a pair
appended to a scratch copy of each real ledger converges through the sweep's real merge lane in
one merge and two no-op sweeps with no conflict path (52 ms for the 4.4 MB strategic-scan
ledger). `core/scripts/tests/test_readings_ledger_merge.py` pins it, with a control that
removes the registration and reproduces the wedge; twelve mutations of the handler and its
registration each turn a named test red.

**NOT fixed.** Dormant on a box until its daemon restarts (rb-2952@ayoai-mind), like every registration.
Without a base, an entry deleted on one side comes back from the other, and an entry rewritten
from heading to last line, sharing no long line with its old copy, is kept beside it
(`test_readings_ledger_merge_a_full_rewrite_is_kept_beside_the_old_copy` pins that as a
decision). In-place finalisation of an entry (zeta) still freezes the file: the handler refuses
it rather than guess which version is newer, and the reconcile skill's class (b) procedure
applies.

### Decision: `agents/<name>/retrieval-utility-features.jsonl` — class (a), line-union handler (item 514, 2026-12-25)

Recorded at creation, per step 4 of the rule that the `commons-lane-ledger.jsonl` decision cites, so the store never existed unclassified. It is training data for a later small model that would judge retrieval relevance (or a better `--infer`); nothing reads it yet.

**Schema.** One row per explicit `utilization-feedback.py` verdict (`--helpful` or `--all-helpful`, method `manual` or `all_helpful`) whose counters and manifest write-back landed: `{ts, agent, goal_id, manifest_ts, schema_version, categories, method, superseded, inference_stats, unmatched_helpful, items}`. `items` is every retrieved item in retrieval order (tree nodes, then supplementary), each `{id, type, position, summary, distinctive_tokens, helpful}`; `helpful` is the model's label, and an item it did not name is `false`. `superseded` names the non-positive method an explicit verdict corrected, with that pass's `inference_stats`. `(goal_id, manifest_ts)` is the key a rerun checks so it never writes a row twice. Text is capped (`summary` 240 characters, 10 tokens, 10 categories of 200 characters), and a field holding a key-shaped token or a 41-character hex run is set to null and named in `withheld`.

**Writers enumerated.** One, `utilization-feedback.py` `log_features`, one `_judgment_log.append` (`_fileops.locked_append_jsonl_many`) call per verdict, after the manifest write-back. It is fail-open: a failed write is one stderr line and changes neither the script's output, its writes nor its exit code. Nothing rotates, prunes or rewrites a row and no store-hygiene entry names it, so a line-union cannot resurrect a removed row. `core/scripts/tests/test_utilization_feedback_features.py` pins the handler, that premise, and that the writer's bytes are `_dump_jsonl`'s.

**Snapshot blacklist.** Exact entry under the agent kind (`_fileops._SNAPSHOT_BLACKLIST`, `history.md`), added with the writer, as for `commons-lane-ledger.jsonl`: `save_history` would otherwise snapshot the whole file on every append, up to `DEFAULT_SNAPSHOT_CAP` (500) copies of a file growing to tens of MB. Restore value is nil: the store is append-only, so the file is its own history. Rows are large: about 520 B an item, so 15.6 KB at 30 items and 42 KB at 81, the g-115-3134 mean manifest (measured on a fixture). At most 768 explicit verdicts a month (inference) is about 12-32 MB a month across the fleet. A reviewer may prefer lower caps or one shared judgment log.

**NOT fixed.** Dormant on a box until its daemon restarts, like `commons-lane-ledger.jsonl`. Nothing caps the object.

### Decision: `world/commons-lane-ledger.jsonl` — class (a), line-union handler (g-306-652, 2026-11-12, alpha, `uname -r` 6.8.0-142-generic)

Recorded per guard-1816@ayoai-mind step 4. The store is new with the commons contribution lane
(`commons-contribution.md`) and every box of a world appends to it, so it was registered before any
writer ran: it never existed as an unclassified class (b) file.

**Writers enumerated (read 2026-11-13, after the send stage landed).** Two writers, both through
`_fileops.locked_append_jsonl_many` (the list API, not N single appends: guard-5469@ayoai-mind):
`commons_lane.sweep` (one call per sweep: the sweep's rows and one summary row) and
`commons_send._append` (one call for the run's `duplicate` rows, one per batch of outcome rows, one
for the run's `send` summary row; a ledger that cannot be written after a contribute is reported and
the next run resends the same content, which the gateway merges). A grep of `commons-lane-ledger`
across `core/`, `.claude/` and `mind_api/` finds it named only by the lane (module and wrapper),
its registration, its snapshot-blacklist entry, their tests and the docs; `commons_send` is
imported by nothing (a test reads the importers). Nothing rotates, prunes, rewrites or deletes a
row, so there is no removal path, which is what lets a base-less union stand (guard-1816@ayoai-mind). A
retired source entry is retracted by a later tombstone row, never by deleting one (rb-3127@ayoai-mind).
The send rows are union-safe for the same reason the sweep's are: each is keyed by `key` and
chosen by `ts`, and two boxes that send the same record append two equal `contributed` rows.
Observed: `_fileops.acquire_lock`, which the sender's one-per-world lock rides, delegates to the
storage backend and `*.lock` files are excluded from the own-cloud sync; not measured in this unit
is whether an own-cloud backend's lock is held across boxes. Until it is, the lock is per box: two
boxes of one world that send at once both contribute (the gateway merges identical content) and
the daily cap can be overshot by one batch until their rows have unioned.

**Why a handler and not the fence.** A sweep takes no decision from what the store holds beyond
an idempotence check against a read made before the append. Two boxes sweeping the same entries
append two rows of equal content, which is harmless: the reader keys by `key` and takes the
latest row by `ts` (`commons_lane.ledger_state`), and the earliest `baseline` row wins. There is
no in-cycle decision for a fence to protect, unlike a one-row-per-day store. The handler is
`merge_append_only_jsonl`, the commutative line union (guard-1055@ayoai-mind). `merge_handler_for(<world
path>/commons-lane-ledger.jsonl)` returns it (guard-1733@ayoai-mind, read 2026-11-12), and
`core/scripts/tests/test_commons_lane.py` pins the registration AND that the operator-edited
`commons-lane.yaml` beside it is NOT registered (fence-only).

**The config beside it.** `commons-lane.yaml` stays fence-only. Its writers are the operator's hand edits
and `commons_lane.arm`, which only ever CREATES it: through `_fileops.locked_modify_yaml`, refusing once a
file is there after the lock is held (`test_commons_lane_arm.py` pins both). No writer rewrites an existing
config, so there is no in-cycle decision for a handler to protect. Not measured: two boxes arming one world
in the same moment on an own-cloud backend.

**Snapshot blacklist.** Added to the world `_SNAPSHOT_BLACKLIST` in `_fileops.py`, decision
recorded in `history.md` (guard-2415@ayoai-mind): an append-only file IS its own history, and each
`locked_append_jsonl_many` call would snapshot the whole file.
`core/scripts/tests/test_fileops_snapshot_blacklist_and_gzip.py` pins the entry.

**NOT fixed.** Dormant on a box until its daemon restarts (rb-2952@ayoai-mind), like every registration. A
union keeps no order, so no reader may rely on position (`ledger_state` sorts by `ts`). Equal
rows from two boxes both persist; every count is by key, not by row.

### Decision: `agents/<name>/board-triage-features.jsonl` — class (a), line-union handler (item 515, 2026-12-25)

Recorded at creation, per step 4 of the rule that the `commons-lane-ledger.jsonl` decision cites, so the store never existed unclassified. It is training data for a later small model that would propose board-post dispositions; nothing reads it yet.

**Schema.** One row per `board_triage.py dispose` disposition that landed (FYI, DO_NOW, GOAL or NOTED_NOT_FILING): `{ts, agent, msg_id, channel, post, disposition, touches, covers, goal_id, priority, reason}`. `post` is what `scan` showed of the post, recomputed at the verdict: `{type, author, is_peer, tags, reply_to, work_ask, cc_only, deadline, age_hours, text_chars, text_sha, text}`. `disposition` and its flags are the label: `touches` for DO_NOW, `covers` or the new goal's `goal_id` (and `priority`) for GOAL, `reason` for NOTED_NOT_FILING. `(msg_id, agent)` is the key a rerun checks so it never writes a row twice. A refused, over-budget or failed disposition exits before the writer and is never logged.

**Text.** `text` is capped at 2,000 characters, `reason` at 300 and tags at 20 of 120 characters; each is checked whole before the cut, and a field holding a key-shaped token or a 41-character hex run is set to null and named in `withheld`. A peer deployment's post (`is_peer`) always has `text` null and named in `withheld`: its words belong to another world. `text_sha` (the first 16 hex characters of the text's sha256, under the 41-character rule) and `text_chars` stay for every post. A reviewer may prefer to withhold the text of every post.

**Writers enumerated.** One, `board_triage.py` `log_features`, one `_judgment_log.append` (`_fileops.locked_append_jsonl_many`) call per disposition, after the JSON is printed. It is fail-open: a failed write is one stderr line and changes neither the script's output, its writes nor its exit code. Nothing rotates, prunes or rewrites a row and no store-hygiene entry names it, so a line-union cannot resurrect a removed row. `core/scripts/tests/test_board_triage_features.py` pins the handler, that premise, and that the writer's bytes are `_dump_jsonl`'s.

**Snapshot blacklist.** Exact entry under the agent kind (`_fileops._SNAPSHOT_BLACKLIST`, `history.md`), added with the writer, as for `commons-lane-ledger.jsonl`: the file IS its own history, and each locked append would otherwise snapshot the whole file, up to `DEFAULT_SNAPSHOT_CAP` copies. A row is about 0.55 KB plus the post's text: 1.1 KB for a 600-character post and 2.5 KB at the 2,000-character cap (measured on a fixture post). At most 8,300 dispositions a month (inference: 830 selections times the scan cap of 10) is at most about 21 MB a month across the fleet, about 9 MB at the 1.1 KB row.

**NOT fixed.** Dormant on a box until its daemon restarts, like `commons-lane-ledger.jsonl`. Nothing caps the object. On an own-cloud box each disposition is one more whole-object PUT of this file, where g-374-1318 moved the HANDLED receipts to one flush a pass.

### Decision: `world/readings/place-size-ledger.jsonl` — class (b), fence NOT handler (g-388-03, 2026-12-03, alpha worker Body, `uname -r` 6.8.0-142-generic, own-cloud)

Recorded per guard-1816@ayoai-mind step 4, at creation. Append-only JSONL: one run of the size reading writes one row per environment lane (four rows), and the readout reads them back. `merge_handler_for("world/readings/place-size-ledger.jsonl")` returns `None` (called 2026-12-03, with `world/readings/burn-meter.jsonl` → `None` and `world/commons-lane-ledger.jsonl` → `merge_append_only_jsonl` beside it as the controls), so the store is class (b), and this entry keeps it there.

**Writers enumerated (read 2026-12-03).** One writer, `append_rows` in `world/scripts/place-size-signals.py`, through `_fileops.locked_append_jsonl_many` (the list API, not N single appends: guard-5469@ayoai-mind, guard-6904@ayoai-mind). That primitive takes the lock, writes one history snapshot, runs the backend's `append_jsonl_records` inside `_rmw_with_conflict_retry` and appends one changelog row, so a run's four rows land together or not at all (a failed append is exit 1 and nothing landed). A grep of `place-size-ledger` across `core/`, `.claude/`, `mind_api/` and the world's `scripts/`, `conventions/` and `readings/` finds it named only by that writer, its reader `place-size-readout.py`, the baselines file beside it and two runtime-state files of the daemon. Nothing rotates, prunes, rewrites or deletes a row, so there is no removal path, and the recurring goal that runs the writer forbids editing a row by hand.

**Why the fence and not a union handler.** The writer takes no decision from what the store holds: it appends one run's rows. Both cures are open to such a store (guard-1816@ayoai-mind), and the commons ledger above took the union for that reason. This one stays fence-only because the reading runs once a day under one goal claim, so two boxes appending the same object at the same moment is not the case a handler cures; because a handler is a registration in `coordination_merge.py` with its own tests, dormant on a box until its daemon restarts (rb-2952@ayoai-mind), a core change this unit does not otherwise need; and because the reader orders rows by `read_at` and never by file line (guard-3700@ayoai-mind), so a union's lack of order would not change what it reads. The fence is then the whole defense (the table at the top), and the writer holds it through the primitive. `world/scripts/tests/test_place_size.py` pins that `append_rows` makes ONE list-API call with every row, that a run hands all its rows to one append and that a failing append is exit 1; the retry itself belongs to `_fileops` and is shared with the commons writer above, so it is not pinned here.

**Measured (2026-12-03, own-cloud).** Two real runs appended 8 rows, 24,976 bytes, 3,122 bytes a row, and `backend-cat.sh head` read the store, the local file and the baseline as one (`AGREE`, md5 47224e7868aff78f96c7d2b46f50ca7d) after each run. The second append wrote the first history snapshot (one manifest under `.history/snapshots/readings/place-size-ledger.jsonl/`; the first run created the file, so it had nothing to snapshot).

**What caps the object (guard-6904@ayoai-mind).** Nothing yet. At one run a day the file grows by 12,488 bytes a day, about 4.6 MB a year, and each append re-PUTs the whole object, so a year of daily runs costs about 0.83 GB of PUT bytes (365 appends of an object that averages 2.3 MB). The object reaches 20 MB in about 4.4 years: that is the point to revisit, by a segment per year with the reader taking both, or by archiving older rows under archive-before-delete, whichever the goal that finds it chooses. A cadence faster than daily brings the point forward in proportion.

**Snapshot blacklist (guard-2415@ayoai-mind).** No entry in `_SNAPSHOT_BLACKLIST`. Each append snapshots the whole file, which is the O(N²) the blacklist exists to avoid, but at one call a day the file's `.history` is bounded by `DEFAULT_SNAPSHOT_CAP` (500 snapshots, oldest dropped in the write path) and the weekly date-tiered prune, and the precedent at this cadence is `burn-meter.jsonl`, a daily append-only store with no entry (`_fileops.py` names neither it nor `readings/`, read 2026-12-03). The entry becomes right when the cadence rises above daily or the object passes the 20 MB point above: then history.md "To add an entry", steps 1 to 5.

**NOT fixed.** Nothing caps the object (above). Two boxes appending at the same moment on an own-cloud backend is not measured here. The readout reads the local file, so on a box whose mirror lags the store it compares against an older previous row; `backend-cat.sh head` shows whether the mirror agrees. A different measurement writes its own store: the readout reads a row that lacks `lane`, `status`, `read_at` or `version`, or a MEASURED row without `signals`, as an unreadable ledger (exit 3) and never skips it.

### Decision: `agents/<name>/candidate-grooming-features.jsonl` — class (a), line-union handler (item 513, 2026-12-25)

Recorded at creation, per step 4 of the rule that the `commons-lane-ledger.jsonl` decision cites, so the store never existed unclassified. It is training data for a later small model that would propose grooming verdicts; nothing reads it yet.

**Schema.** One row per verdict that `groom_kit.py readback` read back OK and the verdicts file names: `{ts, agent, goal_id, ledger_ts, ledger_store, kit_version, verdict, necessity, cites_count, features}`. `verdict` is the ledger row's, the label that landed, never a proposal. `(goal_id, ledger_ts)` joins the row to its ledger row, which keeps the note, and is the key a resumed readback checks so it never writes a row twice. `features` is the prep slice entry the verdict was judged on, less `previous_ledger_notes` (their text stays in the ledger): their count as `previous_notes`, the last one's verdict as `last_noted_verdict`, and any field holding a key-shaped token or a 41-character hex run set to null and named in `withheld`.

**Writers enumerated.** One, `groom_kit.log_features`, one `_fileops.locked_append_jsonl_many` call per readback. It is fail-open: a failed write is one stderr line and changes neither readback's output nor its exit code. Nothing rotates, prunes or rewrites a row and no store-hygiene entry names it, so a line-union cannot resurrect a removed row. `core/scripts/tests/test_groom_kit_features.py` pins the handler, that premise, and that the writer's bytes are `_dump_jsonl`'s.

**Snapshot blacklist.** Added to the agent `_SNAPSHOT_BLACKLIST` in `_fileops.py` as an exact name, recorded in `history.md`, as for `commons-lane-ledger.jsonl`: the store is strictly append-only, so the file IS its own history, and each locked append would otherwise snapshot the whole file, up to `DEFAULT_SNAPSHOT_CAP` copies. A row is about 1.1 KB (measured on a fixture entry), so about 400 rows a month (inference) is about 0.45 MB a month across the fleet.

**NOT fixed.** Dormant on a box until its daemon restarts, like `commons-lane-ledger.jsonl`. Nothing caps the object.

### Decision: `agents/<name>/decision-rule-features.jsonl` — class (a), line-union handler (item 542, 2026-12-26)

Recorded at creation, per step 4 of the rule that the `commons-lane-ledger.jsonl` decision cites, so the store never existed unclassified. It is training data for a later small model that would propose Phase 8e decision rules, or judge them duplicates; nothing reads it yet.

**Schema.** One row per `decision-rules-append.py` call that reached a verdict: no rule (empty stdin), all skipped, refused by the tree-growth bound (exit 1), or written. `--dry-run` and the three error exits (invalid JSON, a payload that is not an object or array, a missing node) log nothing. `{ts, agent, goal_id, node, node_resolved, node_read, node_sha, no_rule, rules_sha, rules_in, verdicts, refused_rule, existing_count, existing_shas}`. `rules_in` is the model's proposal, `{if, then}` per rule; `verdicts` holds one entry per rule, `appended`, `skipped` (with `matched_sha`, the rule it overlapped), `refused` or `malformed`, each with `rule_sha` of the formatted line. `refused_rule` names the growth rule that refused. The node's existing rules are kept as `existing_count` and `existing_shas` (16 hex of each `- IF` line, at most 200), never their text, so this git-tracked file copies no rule text out of the tree; `node_sha` is 16 hex of the node's bytes before the write. When the no-rule path cannot resolve or read the node, `node_read` is false and those fields are null, never an empty list. `node_resolved` is `world/...` or repo-relative, else null. Each clause is checked whole and then capped at 1,000 characters, and `rules_in` holding a key-shaped token or a 41-character hex run is set to null and named in `withheld`. `(goal_id, node_resolved or node, rules_sha)` plus a hash of `[existing_count, existing_shas]` is the key a rerun checks, so a rerun on the node as it stood never writes a row twice; a verdict after the node's rules changed (a recurring goal keeps its id, item 553), or a re-run on a child node after a refusal, is a new row.

**Writers enumerated.** One, `decision-rules-append.py` `log_features`, one `_judgment_log.append` (`_fileops.locked_append_jsonl_many`) call per call that reached a verdict, after the summary line is printed. It is fail-open: a failed write is one stderr line and changes neither the script's output, the node write nor its exit code. Nothing rotates, prunes or rewrites a row and no store-hygiene entry names it, so a line-union cannot resurrect a removed row. `core/scripts/tests/test_decision_rule_features.py` pins the handler, that premise, and that the writer's bytes are `_dump_jsonl`'s.

**Snapshot blacklist.** Exact entry under the agent kind (`_fileops._SNAPSHOT_BLACKLIST`, `history.md`), added with the writer, as for `commons-lane-ledger.jsonl`. A no-rule row is about 0.5 KB, a one-rule row on a six-rule node about 0.75 KB, and a row at the 200-hash cap about 4.6 KB (measured on fixtures). At most about 776 calls a month (inference: the deep closes, since Phase 8e is deep-only) is under about 0.6 MB a month across the fleet at the typical row.

**NOT fixed.** Dormant on a box until its daemon restarts, like `commons-lane-ledger.jsonl`. Nothing caps the object. A rule's hash changes once Phase 4.04 stamps `— applied: N` on it, so a join on `existing_shas` holds for the node as it was at the call.

### Decision: `agents/<name>/fresh-eyes-signal-features.jsonl` — class (a), line-union handler (item 556, 2026-12-26)

Recorded at creation, per step 4 of the rule that the `commons-lane-ledger.jsonl` decision cites, so the store never existed unclassified. It is training data for a later small model that would score a fresh-eyes briefing, or judge whether to act on it; nothing reads it yet.

**Schema.** One row per `self-assess-and-decide.sh` call with `--target` (the Phase 5.5 calls of `/fresh-eyes-review` and `/fresh-eyes-program`); the program pre-pass passes no `--target`, carries no model scores and logs nothing. `{ts, agent, review_type, target, signals, unknown_keys, derived, decision, program_verdict, target_sha, briefing, briefing_why, envelope_sha, inputs_sha, seq, version}`, plus `withheld` when a field was withheld. `signals` keeps the documented envelope keys as given, with the prose's checks below on every string in them, a nested object's key included, each searched as itself with ASCII word boundaries (a key shape sets `signals` to null and names it in `withheld`; an address is `[mail address]`, uncounted); any other key is named in `unknown_keys`, never its value, with the same checks on the name (a key shape sets `unknown_keys` to null and names it in `withheld`). `derived` is `{evo_count, confirming_count, effective_evo_count, stale_days, age_source}`. `briefing` is the newest `temp/` file matching the review's `report_glob` (`aspirations.yaml`) written within 6 hours: `{name, sha, bytes, target_body, peer_withheld, mail_shaped, prose, prose_clipped}`. In `prose` the target's body (self.md or program.md, copied whole by stage --compose) is `[<target>.md body, sha <16 hex>]`, never its text, and each paragraph naming a peer deployment's agent (`<name>@<env-id>`, another env, as `board_triage.is_peer_author` reads it) is `[peer text withheld, sha <16 hex>, <n> chars]`, listed in `peer_withheld`. Each mail address (a dotted domain, so a `<name>@<env-id>` agent name or a record id stays) is `[mail address]`, counted in `mail_shaped` (guard-4061@ayoai-mind). The prose is checked whole for a key-shaped token or a 41-character hex run, and for three shapes `groom_kit.KEY_SHAPES` does not hold (`EXTRA_KEY_SHAPES`: an AWS session key id, a Stripe secret or restricted key, a JWT); any hit sets it to null and names it in `withheld`. Then it is cut at 8,000 characters (`prose_clipped`). No briefing, a stale or unreadable one, or an unreadable config is `briefing: null` with `briefing_why`, never an empty prose. `(review_type, target, briefing sha or "none", envelope_sha, inputs_sha)` is the key a rerun checks: `inputs_sha` hashes `derived`, the decision, `program_verdict` and `target_sha`, so a rerun on unchanged inputs writes nothing and a verdict after the envelope, the briefing, the target or the risk list changed is a new row (item 553's lesson). `seq` counts the rows already logged for the same briefing name: 0 is the review's own call, and a sweep's probes (guard-3295@ayoai-mind) count up.

**Writers enumerated.** One, `_fresh_eyes_features.py` `log`, called from the helper's heredoc after the decision is printed: one `_judgment_log.append` (`_fileops.locked_append_jsonl_many`) call per targeted call. It is fail-open: a failed write, a missing module or an unreadable features file is one stderr line and changes neither the helper's JSON nor its exit code. Nothing rotates, prunes or rewrites a row and no store-hygiene entry names it, so a line-union cannot resurrect a removed row. `core/scripts/tests/test_fresh_eyes_signal_features.py` pins the handler, that premise, and that the writer's bytes are `_dump_jsonl`'s.

**Snapshot blacklist.** Exact entry under the agent kind (`_fileops._SNAPSHOT_BLACKLIST`, `history.md`), added with the writer, as for `commons-lane-ledger.jsonl`. A row with no briefing is about 0.75 KB and a row at the 8,000-character cap about 8.9 KB of ASCII (measured on fixtures; a non-ASCII character is written as a `\u` escape, so it can take up to six bytes). About 224 calls a month (measured: the journals' fresh-eyes decision rows, 2026-11-26 to 2026-12-26) is under about 2 MB a month across the fleet at the cap.

**NOT fixed.** Dormant on a box until its daemon restarts, like `commons-lane-ledger.jsonl`. Nothing caps the object. The 6-hour newest-file rule can take a stale briefing when a review reruns hours after a failed one; the row names the file and its sha, so a reader can check.

### Decision: `agents/<name>/fresh-eyes-code-features.jsonl` — class (a), line-union handler (item 587, 2026-12-27)

Recorded at creation, per step 4 of the rule that the `commons-lane-ledger.jsonl` decision cites, so the store never existed unclassified. It is training data for a later small model that would review a file for bugs, or grade a finding; nothing reads it yet.

**Schema.** One row per `fresh-eyes-code-io.py publish` that was not refused (exit 0 or 1; exit 2, a refused or empty findings list or a usage error, logs nothing). `{ts, agent, source_tag, reviewed_agent, head, files, files_why, findings, zero_finding}`. `files` is each `--record-files-json` path with its Phase 1 signature from `--record-snapshot`, `{path, sig}`; a missing or unreadable snapshot, or a file it lacks, takes the `no-snapshot` sentinel, and with no `--record-*` flags `files` is `[]` with `files_why` saying so, never a confident empty set. The files that drew no finding are the negatives. `findings` keeps per finding `{id_sha, finding_id, file, severity, probe_dimension, evidence, citation_unverified}` (`citation_unverified`: the summary ends in `finding-snippet-check.py`'s " (citation unverified)"); the `body`, `summary` and `evidence_snippet` prose is left out, since the files are in git at `head` (`git rev-parse HEAD` at publish time, null when git cannot say). `zero_finding` is one `informs` finding with no file. Each text field is checked whole for a key-shaped token or a 41-character hex run (`_judgment_log.withhold`) and for `_fresh_eyes_features.EXTRA_KEY_SHAPES`, then set to null and named in that object's `withheld`; a mail address becomes `[mail address]` (`_fresh_eyes_features.MAIL`); each text is cut at 1,000 characters. The key is the sorted `id_sha` set (16 hex of each finding_id, so a withheld id still keys), and a row whose findings were all logged before adds nothing, so the documented re-post of failed findings, alone or together, writes no second row. Phase 4.5's removed findings reach `publish` only as body text, so they are not logged.

**Writers enumerated.** One, `fresh-eyes-code-io.py` `log_features`, called after publish's last line (and after the `record:` line) is printed: one `_judgment_log.append` (`_fileops.locked_append_jsonl_many`) call per publish that was not refused. It is fail-open: a failed write, a missing module or an unreadable features file is one stderr line and changes neither publish's lines, the posts, the team-state record nor its exit code. Nothing rotates, prunes or rewrites a row and no store-hygiene entry names it, so a line-union cannot resurrect a removed row. `core/scripts/tests/test_fresh_eyes_code_features.py` pins the handler, that premise, and that the writer's bytes are `_dump_jsonl`'s.

**Snapshot blacklist.** Exact entry under the agent kind (`_fileops._SNAPSHOT_BLACKLIST`, `history.md`), added with the writer, as for `commons-lane-ledger.jsonl`. A zero-finding row over 5 files is about 0.8 KB, a three-finding row over 20 files about 2.6 KB, and a row of 20 findings at the 1,000-character cap over 20 files about 26.7 KB (measured on fixtures). About 35 runs a month (measured: /fresh-eyes-code loads, 2026-11-27 to 2026-12-27) is about 0.1 MB a month across the fleet at the typical row and under 1 MB at the cap.

**NOT fixed.** Dormant on a box until its daemon restarts, like `commons-lane-ledger.jsonl`. Nothing caps the object. `head` is the commit at publish time, not at review time: the signature, not `head`, ties a file to the content reviewed.

## Cross-references

- `core/scripts/coordination_merge.py` — `merge_handler_for` + `_HANDLERS`, the
  authoritative registry; adding a store to class (a) is a commutative handler
  plus one line here
- `core/scripts/_fileops.py` — `acquire_lock` + `_rmw_with_conflict_retry`,
  AND their composition for the CLI lane: `locked_modify_json` /
  `locked_modify_yaml` / `locked_modify_jsonl` each take the lock, refresh and
  read INSIDE the cycle, and retry the cycle on a conflict (read 2026-09-24).
  That is the class-(b) pattern, drop-in; it is mutation-proven through a writer
  for `locked_modify_json` only (g-115-10526). No function here is NAMED
  `locked_rmw`: that name is the daemon's (`mind_api/src/file_locks.py`), which
  adds a per-process thread lock on top of the same `acquire_lock`. Until
  2026-09-24 this line said a CLI "must compose the two primitives itself or
  import the daemon module". That was true of the name, and it hid the composed
  primitives from the goal it was written for
- `core/scripts/tests/test_meta_yaml_conflict_retry.py` — the reference suite
- `rb-2639@ayoai-mind` — per-object stale-IfMatch deadlock (why class (b) wedges)
- `rb-3636@ayoai-mind` — own-cloud write_conflict triage: retry-less / silent-loss /
  fence-wedge sub-mechanisms
- `rb-5250@ayoai-mind` — mutation-proof, because local-backend green is not evidence
- `guard-472@ayoai-mind` — new `locked_*` callers in `_fileops.py`
- `guard-1816@ayoai-mind` — enumerate the writers before choosing a merge semantic; step 4
  is "record the decision here so the next reader inherits it"
- `guard-1153@ayoai-mind` — the cross-granularity transplant a one-sided-key cure must NOT
  become (preserve absent keys; never field-level tiebreak a key both sides hold)
- `core/scripts/tests/test_strategic_focus_merge_and_stamp.py` — the coupled
  merge+writer suite for the class-(a) handler-conservation defect above
- `core/scripts/tests/test_coordination_merge_cost_snapshot.py` — the suite for
  the whole-file newest-wins handler decided above
- `core/scripts/_readings_ledger_merge.py` + `core/scripts/tests/test_readings_ledger_merge.py`
  — the tail-append union for the six readings ledgers decided above
- `core/scripts/commons_lane.py` + `core/scripts/tests/test_commons_lane.py` — the sweep writer
  and the pinned registration of the commons ledger decided above; `core/scripts/commons_send.py` +
  `core/scripts/tests/test_commons_send.py` — the send writer
- `g-115-3177` (the meta_yaml cure), `g-115-3295` (this classification),
  `g-115-1899-b` (the correct-but-non-transferable aspirations conclusion)
