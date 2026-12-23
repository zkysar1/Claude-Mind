# WHY the worker's claim gate reads `executable_by_role` FIRST

Companion to `.claude/skills/worker-loop/SKILL.md` Phase 1 (ROLE ELIGIBILITY).
The SKILL.md keeps the imperative; the narrative and the measurements live here.

## The incident the gate exists for (g-115-5664)

Measured 2026-08-10 on a fleet box: `goal-selector` offered a WORKER Body g-001-05
"Run hippocampal replay" (skill `/replay --sharp-wave`) as the top pick, with
the drain-lane banner reading verbatim:

> This IS the sanctioned top pick — claim it without a deviation code.

`/replay` calls `guardrails-add.sh`, and `LIFECYCLE_DISPOSITIONS["replay"]` is
`reducer-only-by-design` — so a worker following that banner writes guardrails
derived from its own UNMERGED state (the Nth-reducer defect the convergence
forbids), and the artifacts land in the shared world with nothing marking them
pre-merge. It was caught only by opening the skill before claiming; nothing in
the loop prompted that.

It recurred. g-306-284 (which pushes main) and g-115-6886 (which clears the
agent-wide working memory) both reached worker Bodies behind the SKILL-keyed
bridge's skill-less branch, and the drain-lane banner affirmatively promoted
g-306-284. Four first-hand encounters by 2026-09-04.

## Why the GOAL declaration outranks the SKILL bridge (g-306-440)

`executable_by_role` is a deliberate assertion by the goal's author.
`skill_eligibility` is an INFERENCE over a field 919 of 938 live candidates do
not carry. The declaration is therefore consulted first and is decisive where
present; the bridge is the fallback.

`goal_eligibility()` shipped with g-115-7372 and its **only caller was its own
CLI** — the loop still called the role-blind `skill-eligible`, so the gate was
inert on every box. That is guard-1943 exactly (pinning the writer says nothing
about the wiring): the function's own tests stayed green through the entire gap.
The regression tests now assert the CALL SITE in SKILL.md, not just the
function.

## Why `undetermined` is a WORD and not an exit code

Two branches of the bridge cannot answer: a goal naming no skill, and a named
skill the lifecycle table does not map. Both returned `eligible=True` with the
refusal written only into `reason`, and the CLI printed the literal word
`eligible`. A caller reading the verdict rather than the prose saw a PASS — the
guard-1760 class ("a checker must not report what it declined to look at as a
pass").

**The exit code deliberately does not move, and the next reader must not
"finish" this by making it non-zero.** rc is the FAIL-OPEN axis. A non-zero rc
on the can't-judge branch converts "I have no key for this" into a REFUSAL for
~98% of the queue and strands the worker role outright — the exact failure
`skill_eligibility.__doc__` forbids. Discrimination and fail-direction are
different axes and must not be fused: rc stays 0/1, the VERDICT WORD carries
the third state.

## Why the flag ORDER is load-bearing

`skill` is argparse `REMAINDER` (deliberately — guard-920: the production arg
shape is the skill field verbatim, args and all). So a TRAILING `--role` is
swallowed as skill text. Measured on a fleet box, 2026-09-04:

| invocation | stdout | rc |
|---|---|---|
| `goal-eligible --role reducer ""` | `reducer-only` | 1 |
| `goal-eligible "" --role reducer` | `undetermined` | 0 |

The trailing form is the natural way to write it and it fails OPEN, so the
mis-ordered call would have read as a cleared check. Two defenses: the SKILL.md
call site puts `--role` first, and the mis-ordered form now surfaces as
`undetermined` rather than `eligible`
(`test_role_flag_must_precede_the_remainder_skill_arg`).

## Why the banner branch does not break the selector's role-blindness

`LIFECYCLE_DISPOSITIONS["select"]` says there is no worker-specific selection
logic and there must not be one; guard-2783 forbids role-conditional behavior
in a component BOTH roles run. The banner's conditional reads a **field on the
goal** (`reducer_selection_policy.is_reducer_only_row`), never who is reading —
both roles get byte-identical bytes for the same row, and the routing call
stays with the reader in worker-loop Phase 1. Pinned by a test that calls the
emitter twice and asserts equality, alongside the existing raw-source greps
forbidding `skill_eligibility` / `worker_execute` in `goal-selector.py`.

Note the asymmetry that makes the banner worth fixing at all rather than
relying on the Phase 1 gate: a banner waiving the deviation code is the
STRONGEST claim-permit the selector emits, so emitting it over a reducer-only
row actively defeats the fence rather than merely failing to help.

## Why the gate runs AGAIN at the claim boundary (g-306-449)

The Phase 1 call judges the **scored row**. On a worker that row's
`executable_by_role` is null for every candidate it can ever see, so the
select-time gate sits downstream of a filter that already removed everything it
could catch.

Measured 2026-09-05 (alpha, own-cloud), one worker pass:

| population | count |
|---|---|
| emitted scored rows | 1859 |
| …carrying the `executable_by_role` key | 1859 (100%) |
| …with a NON-NULL value | **0** |
| live goals stamped `reducer` in the store | 42 |
| …present in that pool | **0** |
| …with no competing explanation (not deferred, not claimed) | 27 |
| control: comparable unmarked pending goals present in the pool | 1141/1296 (88%) |

The mechanism is `goal-selector.py`'s
`_skip_reducer_only = (_role != ROLE_REDUCER)`, which drops reducer-only rows
before emission. So the 100%-null corpus that two boxes both measured is not
evidence that the field is unwritten — 61 goals carry it — nor that the
pass-through is broken. It is the filter working. Read that way, the goal's
original title ("non-deterministic … so the worker role gate's input is
unreliable") describes a defect that does not exist: the two runs that
disagreed were separated by a real peer write, not by non-determinism.

**What survives is a narrow, real TOCTOU.** A goal scored while unstamped can be
stamped `reducer` before the worker claims it — observed live: a peer write at
`2026-09-05T02:38:25` stamped a goal `reducer` while it sat at RANK 1 in a
worker's pool. Phase 1 consulted the pre-write null; nothing consulted the
record again.

The claim response is the fix's input because it is the whole record, verified
rather than assumed (guard-4003 — a criterion that asks a store for a field it
does not carry is unsatisfiable forever and fails as a plausible "not yet"). On
a worker box the same date, a real claim response returned 25 keys against 28 in the
store record; the only three absent were the query wrapper's own
`asp_id`/`goal_id`/`source`, i.e. **zero goal fields dropped**.

`claim-role-recheck` therefore reuses `goal_eligibility()` on the fresh record —
one role implementation, never a second copy (guard-2676). It is a CODE gate
rather than a prose instruction because a "the LLM must check X" step with no
executable backing is the shape guard-399 forbids.

**Fail-open is deliberate and load-bearing.** An unreadable response, a
non-dict, or an unrecognised role value all return `undetermined` / rc 0. The
corpus is ~100% unstamped, so a fail-closed default would fence off nearly every
goal a worker could legitimately take — the severity finding an earlier measurement already made
against the fail-closed form of this criterion. Only an explicit `reducer`
refuses.

**What the fixtures do NOT cover** (guard-1462 — name the excluded layers): they
inject at the RECORD level, so they say nothing about the claim wrapper actually
producing the file, nor about the worker actually invoking the gate. The null
branch of that upstream path IS covered live (a real claim response from the
production wrapper returned `undetermined`); the `reducer` branch is not
reachable end-to-end from a worker without stamping a goal solely to trip its
own fence, so it is fixture-covered only.

## Why the SOURCE gate keys on claim-HOLDING, not role (g-306-524)

`goal_eligibility` above is FIELD-keyed (`executable_by_role`) and SKILL-keyed
(the bridge). An **agent-queue goal** (`source == 'agent'`) carries NEITHER: the
field is unset and it is usually skill-less. So the bridge answers `undetermined`
on exactly the population a worker can **structurally never claim from its box**.

The structure, measured 2026-09-11 (relayed by the alpha reducer at spark
replay, from worker Bodies on four boxes and a desktop host, 2026-09-06..11):

| fact | value |
|---|---|
| agent-queue goals a worker's box CANNOT claim, in the scored pool | 24 of 2058 candidates |
| …of those in the **top 50** the scorer hands the worker | 7 |
| verdict `goal-eligible` returned for each | `undetermined` (a decline, read as a pass) |

Why the refusal is STRUCTURAL, not a transient: an agent-queue goal is claimable
only on the box holding that agent's DDB runner claim. `owncloud_backend` refuses
every other box `no_claim`, and its own comment says the refusal means "no retry
can ever succeed from here". So on a non-claim-holding box the goal is not broken
and not the reducer's — it is simply unreachable from this machine, and the right
word is the same one a worker already knows how to act on: `reducer-only` (skip,
take the next candidate, file nothing, do not burn a select cycle).

**The key is claim-holding, deliberately NOT role.** A worker co-resident on the
claim box CAN claim the goal (g-001-06 closed `completed_by_role=worker` from
a worker box, 2026-08-31). Keying the gate on "is the reader a worker?" would fence the
majority direction — the goal is reachable from exactly the box the worker is
sitting on — so the predicate is "does THIS box hold the agent's live runner
claim?", and the role/skill logic runs on the box that holds it.

**The probe reuses the ONE ownership implementation** rather than re-deriving
(a runner-token scan, a raw claim-table read, a subprocess):
`owncloud_sync._owned_agents_with_provenance` is the same SSOT the write-side
`no_claim` gate consults in `owncloud_backend._put`, so the SELECT-time gate and
the claim endpoint cannot disagree about who may claim. Three copies of the
ownership predicate would be three things to keep in sync (guard-130), and the
freshness threshold (`OWNERSHIP_STALE_SECONDS`) is already the value
`reclaim_if_stale` enforces for the lock-break.

**Provenance is the verdict, not a boolean.**

| provenance | meaning | gate answers |
|---|---|---|
| `local-backend` | a single machine, NO claim store exists; the daemon's `no_claim` machinery is absent (`no_claim_error` is the empty tuple off own-cloud) | falls through — every queue is claimable on the box |
| `live-claims` | a real judgment, both directions | `agent` in the owned set → eligible path; otherwise `reducer-only` |
| `unknown-machine` / `transient-error` / any exception | the box CANNOT prove what it holds | `undetermined` |

The unreadable-provenance row degrades to `undetermined` on purpose, and this is
the load-bearing half of the design (g-115-8028's direction, which fires ONLY on
provenance `live-claims`). A `reducer-only` verdict asserts a STRUCTURAL
impossibility — "no retry can ever succeed from this box". Making that
assertion on a claim table the box cannot read is the confident-and-wrong error
the `no_claim` gate's own comment names: it would fence a legitimate goal behind
an infrastructure fault. The same three-way fail-open the rest of this module
uses (guard-1760 — a checker may not report what it declined to look at as a
pass, and must not assert the opposite on an unreadable signal either).

**Why the claim-holding box answers `eligible`, not `undetermined`.** On the
box that HOLDS the claim, the can't-judge bridge verdicts (skill-less goal,
unmapped skill) concern **ownership** — "is this goal reducer-only *work*?" —
not **claimability**, which the gate has already settled: the claim endpoint
accepts from here. So the verdict word is `eligible`, and the gate appends its
caution to the bridge's reason rather than erasing it. This is NOT a loosening of
any fence: the refusal paths (role `reducer`, a reducer-only skill, the
worker+refused-skill contradiction) return BEFORE the promotion, so no fence ever
reads through it as a pass. The promotion exists so that the one case the defect
named — the skill-less agent-queue goal — resolves to an actionable `eligible` on
the box that can actually take it, instead of a decline that reads as a pass on
every box and a structural refusal on the one box that is reachable.

**Scope — what this gate does NOT fence.** `source == 'agent'` fires it. A
`cross-agent:<owner>` row is the peer-queue variant (g-115-9230, a separate
goal) and is deliberately NOT fenced here; a `world` row passes through. The
`--source` / `--agent` flags both precede the skill arg (argparse REMAINDER —
the same load-bearing ordering as `--role`, one section up). The `--agent` flag
defaults to this session's agent because an `agent` row in a worker's own pool is
its own queue; it is named explicitly only when judging a row read elsewhere.

g-306-514 source-gated the **DRAIN LANE** (`goal-selector.py`). This is its
**SELECT-time twin**: the drain lane moves a goal's ORDER in the pool, this
settles whether the worker may CLAIM it at all.

## Why the walk judges the WHOLE ranking, and filters BEFORE the cut (g-375-53)

Phase 1 used to cut the ranking to 10 or 40 rows and only then ask
`goal-eligible` once per row, a loop of up to 40 calls that the Body typed by
hand. On 2026-09-28 00:09Z a worker Body on a small local model ran
`select --top 40`, made **0** gate calls, and parked on "SELECT returned no
eligible goal ... agent-queue-fenced ... reducer-only". Its transcript shows one
selector run and five record reads, and nothing else. Measured from another
seat at 00:35Z, 33 of that top 40 passed the gate, and two sibling Bodies
claimed its rank-1 and rank-2 goals within 30 min. A small model skips a
40-step loop; it does not skip one command. `worker_execute.py select-walk`
makes the whole Phase 1 check that one command.

**Why before the cut.** Filtering after a fixed cut lets a run of reducer-only
rows at the top empty the view while claimable work sits at rank 41. On the
2026-09-28 queue that could not happen (26 of 2,923 candidates were
reducer-bound), but the order was wrong, and fixing it costs one pass over rows
already in memory. The walk keeps the scorer's order (guard-5135): dropping a
row moves nothing else.

**Why on the worker side, not in goal-selector.** The selector is ONE component
both roles run, and `LIFECYCLE_DISPOSITIONS["select"]` forbids worker logic
inside it ("There is no worker-specific selection logic and there must not be
one"; `test_selection_stays_role_blind`). The first cut of g-375-53 put the
walk in the selector's `--top` view and that test refused it. So the walk runs
the unchanged selector once (`--top` wide enough to hold every row) and judges
its output here, which is the worker loop consulting the contract, mechanized.

**Why a supply park must answer the census.** The walk records what it showed
(`sessions/<SID>/select-census.json`). `body-manifest.py park --supply-gap`
refuses, exit 5, until every row in it is claimed or named in
`--decline <goal-id>=<reason>`, and until the view is fresh and the walk went
deep enough (`--top 40`, or a shorter view that exhausted the ranking). A Body
that never asked the gate has no census, so it cannot declare "no work". The
reducer-gone park (Phase 0.5) and the loop-exhaustion fence pass no flag and
are unchanged. The declines are the record a later `requires_capability` pass
can mine for locus-bound goals.

## Why the role read runs UNDER the claim (g-375-110)

Phase 1 used to have a worker read an `undetermined` row's record with
`aspirations-query.sh --full` BEFORE claiming it, and Phase 2.9 then read the
same record again from the claim response. `undetermined` is the common
verdict: 919 of 938 live candidates name no skill (above), so the bridge
declines on most rows. Measured 2026-10-02 on the zc worker Bodies, after the
reducer lapse, from transcripts (tool, script and flag names and goal ids
only) and the Body traces:

- One model call took 33 to 735 s, so every read before the claim cost minutes.
- Select-walk to claim took 22.4 min on one box and 12.0 min on another; a third had
  no claim after 46 min. Over 31 episodes the median was 10 tool calls from
  select-walk to claim (g-375-110 note g110-baseline-1002).
- Convergence: g-115-8602 drew three alpha workers in 35 min. The first worker read it at
  00:43:49, another worker session closed it at 01:09:27, and a third worker claimed it
  at 01:12:47 off its 01:00:45 walk. A row nobody has claimed is visible to
  every walk, so each sibling's read bought nothing.
- Double reading: the third worker ran `--full` on g-115-8602 before its claim (01:03:36)
  and again after it (01:14:21).

The read before the claim existed so that no worker EXECUTES a reducer-only
goal (g-115-5664, above). That needs the read before the first ACTION, which is
where guard-2803 places it, not before the claim, and Phase 2.9 runs before any
execution. So the claim moved first: a worker claims the first eligible or
undetermined row straight after select-walk and judges the role from the claim
response, which IS the full record. A misfit is released unstarted with
`--reason-kind role`, so its `release_negatives` entry is typed and countable
(g-115-8163), and the next Body to claim the goal reads why the last one let go.

What claim-first costs: a misfit row is held for one record read, and siblings
walk past it meanwhile. The old order charged that same read to every sibling,
in parallel, on rows any of them could take. After the release the Body claims
the NEXT row of the same walk rather than walking again: neither the scorer nor
select-walk reads `release_negatives`, so a new walk would rank the released
row first and hand it straight back (the hoists now read it; see the last
section). A Body that meets the row on a later
cycle claims it again and reads the `role` entry, which names why the last
Body let go, in the claim response at Phase 2.9. A released row also stays in
the walk's census, and `supply_gap_refusals` asks a decline for every census
row, so the supply-gap park text names released rows among those to decline. Reducer-STAMPED rows are not
affected: the selector never shows them to a worker, and the claim-boundary
recheck above (g-306-449) still warns on one stamped after it was scored; its
message now names the same `--reason-kind role` release.

## Why the hoists read a derived role-release signal, not a stamp (g-115-13107)

Three selector surfaces name a lane or owner goal AHEAD of the scorer's own pick
and attach "claim it without a deviation code" or prescribe a deviation to it:
`apply_strategic_focus_floor`, `emit_strategic_focus_banner` and
`apply_owned_redetection_floor`. None of them asked whether the Body reading was
the reducer. They now pass their nominees through `split_reducer_bound`, which
keeps out, for any Body that is not a confirmed reducer, (a) a row declaring
`executable_by_role: reducer` and (b) a row with a `kind: role` entry in its
`release_negatives` inside the last 24 hours (`score_goal` emits the newest such
`at` as the sparse row key `role_release_at`). The drain lane's own gate
(g-115-8865, g-306-514) is unchanged.

**Why derived data and not a stamp written by the release.** A stamp is
permanent and one Body's judgement can be wrong. This goal's own first two role
releases (one fleet box, 2026-11-01 07:25 and 2026-11-02 03:59) described the
tree-encoding work of g-376-239, a closed instance, not this goal's framework
edit; a stamp written on the first would have hidden a worker-eligible fix from
every worker walk, because select-walk drops stamped rows. The three specimens
on the record (g-376-239: four role releases in under 2 h; g-363-238: four in
4.5 h; g-115-13715: three, then a fourth) were releases of goals the reducer then
closed itself, so the window is sized to cover those spans and no more. A dated
read ages out; a stamp does not.

**What it does not do.** The goal stays in the pool at its own score and
select-walk still lists it as `undetermined`: claim-first, judge-under-the-claim
(g-375-110) is untouched. What goes is the AMPLIFIER, the hoist that put the same
declined goal at index 0 for every worker on every select. A reducer keeps both
classes of row, since a worker's "not worker work" is the reducer's cue.

**Measured 2026-11-02 for g-115-13107 (alpha worker, kernel 6.8.0-142-generic).**
`goal-selector.py` has no pool-level filter on `executable_by_role`:
`is_reducer_only_row` is called by the drain lane (g-115-8865), the drain banner,
the reducer-only floor and the three surfaces above, and select-walk is what
drops stamped rows. The 2026-09-05 paragraph above attributes the absence of
stamped goals from the pool to `_skip_reducer_only`, which exists only inside the
drain lane; this section (g-115-13107) did not re-measure that population.

## Why a store write the goal's own outcomes NAME is the worker's, and every other is not (g-115-5582)

**The split.** Two Bodies of one agent ran the same recurring measurement goal 21 h
apart, on two boxes (2026-08-07 and 2026-08-08). Both took every measurement. The
first declined the write of the goal's declared deliverable, a knowledge-tree node, on
this table's reading that a tree write is encoding and reducer-only for a worker; its
numbers stayed in the outcome note and the node never moved. The second performed the
write, reading worker-loop's "Do NOT create the rb/guardrail/tree artifact here" as
scoped by "here" to the capture lanes. Both closed green, so nothing failed and nothing
surfaced. The stricter reading also cost real work: the node still held the older
values, so the next fire re-measured every metric, and the two fires' numbers
disagreed.

**Why it is a correctness defect and not a waste one.** Under the stricter reading the
Body executing the goal cannot satisfy one of the goal's own verification outcomes,
and the goal closes green regardless. A criterion no Body can meet has stopped
discriminating. No reading that makes a declared outcome vacuous can be correct, so
the ruling rests on that and not on the cost of the re-measure.

**Why a field, not the better-worded judgment.** "A write that IS the goal's declared
deliverable is work; a write that is learning ABOUT the work is encoding" is correct
in substance, and it is still a judgment: it is exactly what two instances of one
reasoner answered opposite ways in good faith, and shipping it as prose re-arms the
split. `worker_execute.deliverable_write_verdict` reads a field the Body already
holds instead: the write's target is NAMED in the goal's own `verification.outcomes`,
or it is not. Two Bodies applying it cannot diverge. The strategic-focus directive is
the precedent: its title-based clause carries a known under-count, while its
`recurring: true` clause was written as a field test and does not inherit it.

**Why every doubt resolves to reducer-only.** An undeclared target, an unreadable goal
and a non-`.md` target all answer reducer-only. The failure mode is then a worker
declining a write that arguably was its deliverable, which the reducer recovers on its
next pass. The looser form fails the other way, a worker writing a store nobody scoped
it to touch, and no later pass recovers that. It is the opposite direction from
`claim-role-recheck`, which fails open because refusing a CLAIM strands the worker role;
declining one WRITE strands one write. It also improves goal-writing: to let a worker
perform a store write, the goal must DECLARE it in `verification.outcomes`.

**What the matcher reads (measured 2026-11-21).** Of 1,656 open goals (1,640 pending,
16 in progress), 1,237 carry outcome strings, none of them a non-string, and 107 name
at least one `.md` file: 88 bare names, 19 `world/` or `meta/` paths, 13
framework-relative paths and 16 other relative paths. A bare name must equal the
target's basename. A path must be a component-aligned suffix of the target's path,
with the virtual `world/` or `meta/` prefix also tried without it, because a
deployment names its real roots. A `*.md` glob tokenizes to `.md`, which is not a
name. A root-level file is declared by its bare name: a prefixed form cannot be
matched against a root with another name, and that fails toward reducer-only. The
test cannot tell the file a Body will write from the file it names, so the Body passes
the path it is about to write, exactly as it will write it.

**What it does not decide.** (1) Whether concurrent worker writes to the tree are safe
in general: the ruling scopes only to writes a goal DECLARES, and nothing here is a
concurrency permission. (2) Hypothesis resolution (reducer-only by design, Phase 3.65)
and the governed JSONL stores: only `.md` targets take this route. (3) Naming is the
whole test, so an outcome that names a file only to READ it declares it too; the
goal's author controls that by how the outcomes are written. (4) `outcomes_agent_leg`
is not read. (5) It does not contradict g-306-199: the `exp_capture` lane records
learning ABOUT the work unit and the reducer writes it; this row is the other side of
that boundary, the goal's own deliverable.

**What it leaves open.** `lifecycle-gaps` derives its stage list from the disposition
table's own keys, so a stage nobody listed (the 2026-09-04 relay on this goal names
the precheck stage) reads as complete. Adding this row does not change that. Deriving
the list from an independent source, the skills that exist or the phases the close
dispatches, is the open half of the same defect class.

## Why claim-top runs ALONE in its own Bash call (g-353-13698)

claim-top's verdict (CLAIMED / HELD / NO-CLAIM) is the LAST line of its own output.
When the call is chained behind another command (`read ... && worker_execute.py claim-top`),
the long preceding read fills the Body harness's 30,000-char inline limit, and the
combined `2>&1` stream's first ~2,000 chars — the preview a reader actually sees — hold
the preceding output, cutting the verdict off. Measured 2026-12-11 (the record filed this
goal): 50 of claim-top's outputs spilled past the cut and only 21 previews held a verdict.

The fix has two halves. In the code, `claim_top` buffers the walk's stderr banners and
emits them in `finally`, AFTER the verdict, so the verdict is the first content of the
merged stream (stdout untouched — the byte-identical and last-line contracts hold). In
the loop, Phase 1 runs claim-top ALONE: no preceding command in the same Bash call, so
nothing precedes the verdict in the preview. The chained-claim-top gate
(`core/scripts/chained-claim-top-gate.sh`, registry needle `worker_execute\.py.*claim-top`)
warns when claim-top is chained behind another command; it is advisory (`permissionDecision:
allow`), mirroring the piped-wrapper gate triad — a warning, never a hard block. The
predicate lives in `_chained_claim_top_predicate.py`; override token
`CHAINED_CLAIM_TOP_OVERRIDE`.

## Why a repository file is not a store write (g-378-17707)

**The defect.** Every doubt about a store write resolves to reducer-only, and "not a
`.md` file" was one of the doubts. A code file is not a `.md` file, so a Body that
asked about a script or a test got `reducer-only`, followed the sentence that tells
it to release a goal whose whole work is that write, and released with
`--reason-kind role`. That hides the goal from every worker for 24 h. The filing
goal's census: one idle Body with 32 goals hidden this way, at least 16 of them code
work.

**The ruling.** A repository file is the worker's work whatever the outcomes name,
and the verdict is given from the path alone, without reading the goal. It is
admitted by identity: a framework path of this checkout (`core/`, `.claude/`,
`mind_api/`, `CLAUDE.md`), code under the world store's `scripts/`, or a file with a
source suffix outside the stores (a product repository's code). The suffix list
leaves out `.jsonl`, `.yaml` and `.json` on purpose: the governed stores, working
memory and the tree index are written in them. "Not a known store" is not the test,
so a path nobody recognizes stays on the store route and stays reducer-only: a
non-code file in a product repository (a manifest, a README) is not admitted either
and takes the field test. The constitutional anchor files answer reducer-only with
their own reason, because no Body edits them and a release to the reducer does not
get one edited.

**What it does not change.** The governed JSONL stores, working memory and an
undeclared `.md` store file answer reducer-only as before, and a `.md` store file the
outcomes name is still the worker's (g-115-5582).

## Why a role release names its act (g-378-18833)

**The defect.** A `role` release hides the goal from every worker for 24 h, and since
g-378-18929 it also writes `executable_by_role: reducer`, which does not age out. The
word was free to use, so it carried whatever the releasing Body meant by "not mine".
Measured 2026-12-22 over the releases of the 14 days before it that the queue and its
saved copies still held: 146 of 2,165 were `role`, on 102 goals, and the judge read none
of them as reducer-only from the goal's skill. Read by hand, 93 named one of the six
acts a worker leaves to the reducer. 10 named one and misapplied it, such as "pushing
main" for a product repository. 43 named none: another box or seat is needed, "I may not
review my own work", "filing goals is reducer-side", too long for this window. So 53 of
the 146, on 47 goals, hid work from every worker on a reason no contract gives. One of
them was a sweep due every 1.2 h: it closed 53 times in the five and a half days before
the stamp and 3 times in the 34 h the stamp stood.

**The ruling.** A `role` release names the act with `--role-act`, one token of
`reducer_selection_policy.ROLE_RELEASE_ACTS`. Without one the daemon records the release
as `other`, which skips the releasing box for 1 h and hides the goal from nobody else,
and the caller sees a warning that says so. The kind stays `role` when the record is
already marked `executable_by_role: reducer` and when a reducer released it. A goal that
only its skill reserves reads `other`: the skill keeps every worker off it whatever the
release says, and asking the skill bridge would load `worker_execute.py` and seven modules
behind it into the daemon, so every commit to one of them would restart it. None of the 146
was such a goal.

**Why a token and not a reading of the reason.** Classifying release prose was tried and
measured at 62.5% false positives (`core/config/conventions/aspirations.md`, *Typed
release negatives*). Only the releasing Body knows which act it met, and having to pick
one of six words is the check: naming the acts at claim time had already cut invented
role releases from 8 of 10 claims to 1 of 11 (rb-101743@ayoai-mind).

**Why a retype and not a refusal.** A release must never fail closed, because a refused
one strands the claim. A wrong `other` costs one more claim by another Body, whose ROLE
line lists the six words. A wrong `role` costs every worker the goal. The wrapper refuses
only a word that is no act, as it refuses an unknown kind.

**What it does not change.** A named act still hides the goal and stamps it, and nothing
checks that the act is true: a Body that names the wrong one leaves a typed claim the
next reader can test.
