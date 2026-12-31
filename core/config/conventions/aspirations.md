# Aspiration JSONL Format

Aspirations use JSONL (one JSON object per line) with script-based access:

## File Layout

### World Queue (collective task list — `world/`)
- `world/aspirations.jsonl` — Live active/pending world aspirations
- `world/aspirations-archive.jsonl` — Completed/retired (append-only)
- `world/aspirations-meta.json` — Metadata (session_count, readiness_gates)

### Agent Queue (per-agent local tasks — `<agent>/`)
- `agents/<agent>/aspirations.jsonl` — Agent's local work queue (maintenance, decomposed sub-goals)
- `agents/<agent>/aspirations-archive.jsonl` — Agent's completed local tasks
- `agents/<agent>/aspirations-meta.json` — Agent aspiration metadata

### Shared
- `meta/evolution-log.jsonl` — Evolution events (append-only)
- `core/config/world-aspirations-initial.jsonl` — World bootstrap aspirations (copied by init-world.sh)
- `core/config/agent-aspirations-initial.jsonl` — Agent maintenance goals (copied by init-agent.sh)
- `core/config/agent-aspirations-onboard.jsonl` — Onboarding aspiration for subsequent agents

## Dual-Scope Bootstrap IDs

The world queue and agent queue each have a bootstrap aspiration seeded at init
time, and they **share the ID `asp-001`** by convention:

| Source | ID | Title | Seeded by |
|---|---|---|---|
| `world/aspirations.jsonl` | `asp-001` | Explore and Learn | `init-world.sh` (copies `core/config/world-aspirations-initial.jsonl`) |
| `world/aspirations.jsonl` | `asp-002` | Operating Rhythm | `init-world.sh` (same seed file — never-terminal recurring container carrying the `/sprint-planning` cadence goal `g-002-01` (world-scope, so ONE agent claims each firing rather than every agent running its own sprint) and the candidate-grooming sweep template `g-002-03` (instantiated once per live roster agent when the candidate tier is on)) |
| `world/aspirations.jsonl` | `asp-004` | Triage Inbox | `init-world.sh` (same seed file — seeded EMPTY and flagged `triage_inbox: true`; the home for laneless discoveries, which the grooming sweep `g-002-03` re-homes into it; `core/scripts/groom.py` finds it by that flag, never by its id; `core/scripts/precheck-eval.py` cmd_zombies exempts it by the same flag, because a queue never completes by design) |
| `agents/<agent>/aspirations.jsonl` | `asp-001` | Maintain Agent Health | `init-agent.sh` (copies `core/config/agent-aspirations-initial.jsonl`) |
| `agents/<agent>/aspirations.jsonl` | `asp-003` | Orient and Specialize | `init-agent.sh` (appends `core/config/agent-aspirations-onboard.jsonl` for subsequent agents) |

These are **canonically different aspirations** in different files, sharing the
bootstrap ID by convention. Goal IDs similarly share namespace across scopes:
`g-001-01` in `world/aspirations.jsonl` is "Identify learning domain," while
`g-001-01` in `agents/<agent>/aspirations.jsonl` is "Reflect and journal." The parent
aspiration's source (`--source world` vs `--source agent`) disambiguates.

**Agent queues also repeat each other's ids (g-115-8567).** Each agent's queue is its
own id space: the mint takes max+1 over one aspiration in one store, evicted ids
included (`_allocate_goal_id`, `mind_api/src/endpoints/aspirations_write.py`), and every
queue starts from the same seed. So one `g-001-NN` names a different goal in each
agent's queue: on 2026-12-05 the five queues had used 449 distinct ids, 375 of them
in two or more queues (live rows plus evicted census). Anything that compares or joins
ids across agents keys on (queue owner, id): in prose write "alpha g-001-07"; in code
branch on `source`, since only `world` ids are shared. A bare-id join answers
about another agent's goal without any error.

### Rules

1. **Always use `--source world` or `--source agent`** when reading or writing
   aspirations programmatically. The scripts enforce scope — omitting `--source`
   defaults to world, which is correct only when you intend the world queue.
   `iteration-close.sh` reads the queue from the goal id instead, and refuses an
   id that both queues hold. Both close scripts also refuse a `--source` that names
   the one of two such goals this session never claimed, while its claim is on the other.
2. **Qualify scope in narrative contexts** (board posts, journal entries, reports,
   goal descriptions): write "world asp-001" or "`<agent>` asp-001," not bare
   "asp-001," and the same for goal ids. A bare ID in prose is ambiguous when more
   than one queue holds it.
3. **Goal-selector already handles this**: `goal-selector.py` reads from BOTH
   queues and tags each candidate with `source: "world"` or `source: "agent"`.
   Downstream skills propagate `source` per the Source Routing Protocol below.
4. **ID-COLLISION RULE — seed ids are NOT unique across world generations.** A
   running world can hold archived or live aspirations under the same `asp-NNN`
   the current seed gives to something else (measured 2026-08-28: one world's
   archived `asp-002` and `asp-003` were different aspirations from the seed's).
   The seed files define FRESH-world day-one state only, and `init-world.sh`
   copies one only when its target is absent (`seed_needed`). An existing world
   adopts a new seed record, the Triage Inbox for one, through `create-aspiration`
   at the next free `asp-NNN` (see "ID Allocation" below), NEVER by inserting the
   seed's id. Find a seeded record by its role flag or title, not by its seed id:
   the Triage Inbox is the live aspiration with `triage_inbox: true`. Pinned by
   `core/scripts/tests/test_world_seed_goal_intake.py`.

## ID Allocation (g-328-29 — server-side, in-lock)

**The `id` field on `/v1/aspirations/add` is OPTIONAL.** When absent (or
`"auto"`/`""`), the daemon mints the next `asp-NNN` INSIDE the write lock:
max+1 across the target queue's live file ∪ archive, both read under the
same lock that appends the record. Embedded goal ids are minted in the same
lock as `g-NNN-01..` in array order (goals carrying explicit ids under auto
allocation are refused with `auto_id_goal_conflict` — the caller cannot know
the asp number yet). The response returns `aspiration_id` +
`id_allocated: true`; callers read the id back instead of pre-computing it.
Goal ids on `/v1/aspirations/add-goal` were already minted in-lock
(`_allocate_goal_id`) — this extends the same guarantee to aspiration ids.

**Why option (a) — atomic in-lock allocation.** The alternative shapes were
(b) optimistic mint + retry-on-collision (client keeps minting, server
refuses, client increments — leaves the race window and adds a retry loop
every caller must implement) and (c) a dedicated counter file (a second
write surface with its own lock ordering and drift-vs-truth reconciliation).
(a) closes the race at the only place that already serializes queue writes,
adds zero new files, and keeps explicit ids working for transplant and
migration callers.

**The incident this closes** (2026-07, BRD "owncloud-fence-freeze"): two
agents filed aspirations concurrently; both ran the SKILL-layer
`max(NNN across active ∪ archive) + 1` read OUTSIDE any lock, both computed
`asp-334`, and the second write landed as a duplicate id (double-mint).
In-lock minting makes concurrent auto adds serialize and receive distinct
sequential ids.

**Scope and residual risk.**
- Uniqueness is per-queue (world and agent queues share the `asp-001`
  bootstrap id by convention — see Dual-Scope Bootstrap IDs above); the
  mint scans only the target queue, matching the id-space semantics.
- Cross-box residual: two machines filing against different local replicas
  before own-cloud sync converges can still double-mint — the write lock is
  per-box. Today the merge/CAS layer surfaces such collisions; if the
  conflict-rate metric (`GET /v1/admin/write-queue`, g-328-28) shows this
  actually occurring, the documented escalation is a remote-lock-table
  atomic-counter allocator (conditional add — fleet-global, monotonic,
  no scan). **A git-synced deployment (`STORAGE_BACKEND=local`) has no remote
  lock table, so that escalation does not exist for it** (measured on a
  four-body git-synced deployment, 2026-09-29: 51 goals re-id'd by the merge
  driver in five days, some twice). Until an allocator that also works there
  ships (a per-body id namespace, or minting from the pushed max plus a body
  offset), the interim rule is: mint ids from ONE box only. Bodies on other
  boxes relay what they would file (spark capture or a board post) and let the
  minting box file it, and a merge that re-ids a record means every id cited
  before the merge may now name another record, so re-read a cited id by its
  title before acting on it (g-115-11568).
- Format ceiling: `_ASP_ID_RE` (and the CLI's `ASP_ID_RE`) accept exactly
  3-digit `asp-NNN`. The mint's `:03d` format grows naturally past 999
  (`asp-1000`), but downstream update paths would reject it — the same
  ceiling client-side minting had. Expand both regexes to `\d{3,4}`
  (mirroring the 2026-05-19 g-NNN-NNNN goal-id expansion) before the fleet
  approaches asp-999.

## Script-Based Access (Exclusive Data Layer)

The LLM NEVER reads or edits aspiration JSONL files directly. All operations go through scripts.
Two script families — world (default) and agent — operate on separate queues via the same Python engine.

### World Queue Scripts (default — operate on `world/aspirations.jsonl`)

| Script | Purpose | Stdin |
|--------|---------|-------|
| `load-aspirations-compact.sh` | Prints the path of the cached BOUNDED summary (`aspirations-compact-summary.json`): every aspiration shell plus a tiered, goal-capped slice that omits most pending-MEDIUM/LOW goals (2026-10-31: 3041 of 3523 eligible goals omitted), and prints nothing when the file is already in context ("dedup-aware" means that, not goal dedup). **Orientation only.** It is never a goal-dedup or existence corpus: ask `aspirations-query.sh --title-contains` and `--description-contains` with no `--goal-status` (candidate and completed owners count, guard-4938@ayoai-mind). For a count or ratio read the FULL `aspirations-compact.json` (guard-3694@ayoai-mind). g-115-6720 | — |
| `open-user-goals.sh [--json]` | Count and list of OPEN (pending/in-progress/blocked/candidate) goals whose `participants` contain `user`, read from the LIVE store — the user-goal recap's source; the compact summary above is BOUNDED and hides most of them (g-115-13848) | — |
| `program-portfolio.sh [--source world\|agent] [--path FILE] [--json]` | One queue's active aspirations (world by default): completion from `progress` (never a goals[] tally) with each one's first three open goals, completion_health, histogram (<20%, 20-80%, >80%), sources by agent and origin, open-goal categories; fresh-eyes-program 2.4, fresh-eyes-review 2.2 (read-only; rc 2 = unreadable) | — |
| `aspirations-query.sh --goal-status <status>` | Query goals by status across both queues (lightweight) — **LIVE only, see note below** | — |
| `aspirations-query.sh --goal-field <field> <value>` | Query goals by field value across both queues — **LIVE only**, EXCEPT an `id` lookup (g-115-7310): when the live stores hold no record it falls through to the ARCHIVE (a record found there comes back stamped `disposition=archived`) and then to the owning aspiration's `archived_census.evicted_ids` (an evicted id comes back as an `evicted` tombstone row — `terminal_status`, no record, no timestamp). Only a recordless id with no tombstone still answers `[]`, and that empty is the honest `unknown`, not "never existed" (`goal-resolve.py` resolves across every store). Other field values stay LIVE only | — |
| `aspirations-query.sh --title-contains <substr>` | Query goals by title substring across both queues — **LIVE only**. With `--description-contains <substr>` this is the goal-dedup probe: no `--goal-status`, two token sets, the second not your own phrasing (guard-1204@ayoai-mind, guard-4938@ayoai-mind). The two search flags print a flat JSON list of rows keyed `goal_id` (with `asp_id`, `source`, `title`, `status`, `category`); `--goal-field <name> <value> --full` prints whole records keyed `id`. A reader keyed on the other one prints "0 hits" over a full list (g-388-08: 8 searches holding 1 to 90 goals each), so print the shape and the row count before reading a zero | — |
| `aspirations-read.sh --active` | Return active world aspirations as full JSON | — |
| `aspirations-read.sh --active-compact` | Compact active aspirations (no descriptions/verification) | — |
| `aspirations-read.sh --id <id>` | Return one world aspiration by ID: live store first, then silently the ARCHIVE, so a hit shows existence, not location (guard-7484@ayoai-mind) | — |
| `aspirations-read.sh --id <id> --no-goals` | The same record without `goals`, plus `goal_count`; same lookup and 404s. Takes no other flag but `--source` (rc 2). Sent as `?nogoals_id=<id>`, so a daemon older than the flag answers 400 `missing_flag`, never the whole record | — |
| `aspirations-read.sh --summary` | Compact one-liner per world aspiration | — |
| `aspirations-read.sh --archive` | Return archived world aspirations | — |
| `aspiration-window.sh [--since <ts>]` | Aspirations completed in a report window, from all four stores (world and agent, archive and live), archive winning a duplicate id, placed by each stamp's own granularity with BOUNDARY and UNPLACEABLE counted (agent-completion-report Phase 2 step 2) | — |
| `aspirations-read.sh --meta` | Return world aspirations metadata | — |
| `aspirations-add.sh` | Validate + append new world aspiration | JSON |
| `aspirations-update.sh <asp-id>` | Validate + replace world aspiration | JSON |
| `aspirations-update-goal.sh <goal-id> <field> <value>` | Update single goal field in world queue. **Clearing a field**: pass the literal `null` as `<value>` (parsed to JSON null; `true`/`false`/`[]` likewise parse to JSON forms). An empty-string value is REJECTED by the wrapper's required-positional check — `""` is not the clear form. Clearing `defer_reason` with `null` passes the probe-before-defer gate (fires only on non-null defer writes); on a blocked goal the daemon flips status back to `pending`. **`--commit-sha <7-64 hex>`** (g-378-18223) rides ONLY a `status completed` write (rc 1 when misplaced, rc 2 when malformed) and registers the goal's deliverable sha in that SAME write, so the cascade that releases its dependents can read it: a dependent keeps its `blocked_by` entry while the sha is definitively not on origin/main (the delivery gate, `core/scripts/_delivery_gate.py`, which releases on every doubt) and the wrapper prints the `delivery-hold` line. A worker's close derives the sha with `_delivery_gate.py unit-sha`: HEAD only when this unit left an unlanded non-merge commit naming the goal, nothing otherwise. Same semantics in `agent-aspirations-update-goal.sh`. | — |
| `POST /v1/aspirations/update-goal-fields` (Python client `_rt.aspirations_update_goal_fields(goal, {field: value}, source)`; no wrapper) | Several flat fields of ONE goal in ONE locked rewrite, each read back from the authoritative store (g-115-11859). Two callers: the recurring-close counter block (seven fields as seven store rewrites before) and `iteration-close.sh do_verify`, whose queued close stamps flush in one write (a worker close made six rewrites, status plus five stamps, now two; g-374-495). **Allowlist, deliberately narrow**: `consecutive_routine`, `consecutive_deep`, `last_outcome_origin`, `substantive_runs`, `substantive_hits`, `last_substantive_at`, the close stamps `outcome_class`, `key_finding`, `completed_by_role`, `completed_by_harness`, `commit_sha` (non-empty strings) and `verify_verdict` (a non-empty JSON object, replaced whole, or `null` to clear it — a recurring goal reuses its id, so a close that harvested no verdict drops the previous occurrence's; g-374-495, g-115-9104), and `pull_signal` clear-only — the route writes beneath `update-goal`'s gates and cascades, so any other name is refused; adding one means proving it carries neither, and an AST tripwire in `test_update_goal_fields.py` fails the day a per-field gate names an admitted field. A refusal writes nothing; a field the read-back cannot confirm answers 500 `update_not_persisted`; both carry `unwritten`, the exact field names. It runs the CLI writer's whole-store terminal normalizer, as the per-field writes did. | JSON `{"fields": {...}}` |
| `aspirations-add-goal.sh <asp-id>` | Validate + append goal to world aspiration (auto-assigns ID). Gated add pipeline: origin-signal, goal-duplication, **operator-offload** (recurring goals must carry `offload_decision` — see `goal-schemas.md` Recurring Goal Fields; bypass `--override-offload`), stale-read. `--override-all "<reason>"` bulk-bypasses (audited to `world/override-bypass-ledger.jsonl`). | JSON |
| `aspirations-complete.sh <asp-id>` | Mark world aspiration completed + archive | — |
| `aspirations-complete-intent.sh <asp-id>` | Close world aspiration via intent-satisfaction pathway (evidence-gated) | JSON |
| `aspirations-retire.sh <asp-id>` | Mark world aspiration retired + archive | — |
| `aspirations-archive.sh` | Sweep completed/retired world aspirations to archive | — |

> **"across both queues" means WORLD + AGENT, never LIVE + ARCHIVE.** Every
> `aspirations-query.sh` form reads only the two LIVE files — EXCEPT a goal-id
> lookup (`--goal-field id`), which since g-115-7310 falls through: when the
> live stores hold no record it scans `aspirations-archive.jsonl` (a record
> there comes back stamped `disposition=archived`) and then the owning
> aspiration's `archived_census.evicted_ids` (an evicted id comes back as an
> `evicted` tombstone row). Before that fall-through, a lookup by goal-id for
> an archived or evicted goal returned NOT-FOUND, byte-identical to the answer
> for a goal that never existed. Status/title/description sweeps still read
> only the live files, so any lookup deciding "is goal X done?" must STILL read
> `aspirations-read.sh --archive` for non-id filters (2026-07-26: 353 archived
> aspirations /
> 2278 completed goals — not a rare edge; re-measured 2026-08-21: 370 archived).
> The residual empty an id lookup CAN still return is the honest `unknown` —
> a recordless id with no census tombstone — and it must not be read as
> "never existed" (`goal-resolve.py` resolves across every store).
> No `--json`: this wrapper never accepted one and `--archive` already returns a
> JSON list. The flag was silently DROPPED until g-115-5438 made the wrapper
> refuse unknown flags, at which point this documented command became rc=2 —
> which is how a doc-only caller of a swallowed flag surfaces. Confirmed live
> 2026-08-22: `aspirations-query.sh --title-contains <x> --json` now
> exits 2 with an empty STDOUT and the refusal on STDERR, so a caller that pipes
> it into a JSON parser reads a clean "0 hits" and can conclude an owned test red
> is unowned. Drop the flag; the output is already JSON. Prefer keeping the two results
> DISTINCT rather than merging them: a goal completed inside an archived
> aspiration is more finished than a merely-completed live one.
> **LIVE + ARCHIVE is still not every store (g-306-522, guard-5278@ayoai-mind).** A terminal
> non-recurring goal is EVICTED from its aspiration's `goals` list after
> `aspirations_eviction.age_days` (3) and survives only as a bare id in
> `archived_census.evicted_ids`, so BOTH reads return NOT-FOUND for a goal that
> provably went terminal (measured 2026-09-27: seven owner ids of one replay batch,
> in neither store, all census-only). The eviction census is the THIRD lookup:
> `_goal_census.evicted_status_in(items, id)` over the aspiration records already
> read, or `goal-resolve.py <id>`, which checks every store. The census says THAT
> a goal went terminal, never WHEN. Only an id in NONE of the three is an anomaly
> worth reporting rather than skipping.
> Measured cost of assuming otherwise (g-115-3332): a fleet PR probe built on
> the live query alone silently dropped 6 of the 11 findings it was written to
> surface — all owned by one archived aspiration — while reporting its own
> status as `ok`. See `guard-1555@ayoai-mind`, `rb-5272@ayoai-mind`.
| `aspirations-meta-update.sh <field> <value>` | Update world aspirations metadata | — |
| `evolution-log-append.sh` | Append evolution event | JSON |

### Claim-Lifecycle Operations (both queues, `--source`-selected)

| Script | Purpose |
|--------|---------|
| `aspirations-claim.sh <goal-id> [agent-name] [--start]` | Atomically claim a goal for an agent. `--start` (g-374-495) also flips a `pending` goal to `in-progress` in the SAME write, with the aspiration `selection_count`/`last_selected` bump `update-goal status in-progress` fires: a unit start is one store rewrite, not two. Opt-in. Never starts a cross-agent claim (rb-3673@ayoai-mind), a non-`pending` goal, or one that fails `_validate_goal`: the claim stands and the reply's `start` key says why (`applied` \| `already-in-progress` \| `not-applied: ...`); the wrapper prints an ADVISORY for anything else, including a daemon that predates the flag, and makes no second write. A refused claim starts nothing |
| `aspirations-release.sh <goal-id> [--source world\|agent] [--reason <text>] [--reason-kind <token>] [--role-act <act>]` | Release a claimed goal; `--reason` records WHY, `--reason-kind` types it, `--role-act` names the act behind a `role` release (see *Typed release negatives*) |
| `aspirations-complete-by.sh [--source world\|agent] <goal-id> [agent-name]` | Mark goal completed with agent attribution |

Agent name defaults to `$MIND_AGENT` for claim and complete-by.

**This section was titled "World-Only Operations (no agent equivalent)" and said
"claim and release are world-only" until g-306-258.** That was true when written and
is now false: `g-306-238` taught the claim endpoint `&source=agent`, and `g-306-249`
gave the release wrapper `--source`. The wrapper's default is still `world`, so an
agent-queue release that omits the flag silently resolves the wrong queue and
strands the claim — which is precisely why the flag is written out in the table
above rather than left implicit.

#### Typed release negatives (`--reason-kind`, g-115-8163)

A release records a NEGATIVE — "this agent, on this box, did not complete this
goal" — in the goal's `release_negatives` array. `--reason` has always carried
the narrative; `--reason-kind` carries the one token a consumer can actually
query on:

| token | means |
|---|---|
| `locus` | the remaining step needs a machine this box is not |
| `capability` | a credential, tool or permission this agent lacks |
| `role` | the goal needs an act a worker Body leaves to the reducer; `--role-act` names it (property 4). It hides the goal from every agent's workers, so a read that only excludes your own agent is `other` (set its `not_by` first), and so is a step only a person can take (behind the `human_blocked:` defer) |
| `not-due` | timing — a window, a wait, a cadence not yet elapsed |
| `progress` | real progress landed; the goal is still valid and unfinished |
| `other` | none of the above fits |

**Why a token and not a better classifier.** Classifying the prose was tried and
MEASURED: over the 52 live reason strings, the over-matching locus regex returned
8 matches with 3 true (62.5% false-positive) and the under-matching one returned
3 while missing every row gated on a GUI-only tool — those name no host at
all, so a hostname pattern cannot see them. One row reading *"this box can still run
this goal ... NOT FOR LOCUS"* MATCHES the locus regex. No threshold fixes that;
only the releasing agent knows the kind, so only the releasing agent can assert it.

Four properties worth not re-deriving:

1. **`locus` and `capability` are deliberately NOT one token.** A credential
   barrier does not clear by moving boxes (the fleet shares its IAM principals),
   so a consumer that conflates them re-routes work to boxes that also cannot run
   it. Merging them is the natural "simplification" a later reader will reach for.
2. **Absent means UNMEASURED, never "no barrier."** Every row predating the flag
   carries no `kind`, so a consumer must fail OPEN on absence. Reading absent as
   "not locus" would silently mark the entire backlog as locus-clear.
3. **The wrapper nudges but never refuses.** `--reason` without `--reason-kind`
   prints an advisory to stderr and proceeds. Refusing would strand a claim, which
   is far worse than an untyped row — a release must never fail closed.
4. **A worker's `role` release names its act (g-378-18833).** `--role-act` takes one
   of `store-write`, `hypothesis`, `capture-drain`, `worker-refs`, `push-main` and
   `agent-memory` (`ROLE_RELEASE_ACTS`, which says what each one is). A `role` entry
   hides the goal from every worker, so without an act the daemon records the release
   as `other` and says so in a warning. It keeps `role` when the record is already
   marked `executable_by_role: reducer` and when the releaser is the reducer. Why:
   `core/config/rationale/worker-role-gate.md`.

**Readers.** The claim banner (`aspirations-claim.sh`, stderr) prints a goal's count,
kind mix and newest entry to every claimer (g-374-85); the selector reads only
`role` and `locus` entries, inside a window (`reducer_selection_policy`). The count
is surfaced, never scored; why: `core/config/rationale/worker-claim-outcome-note-read.md`.

**The durable locus hold (g-115-16293).** The windowed locus hold expires at
`LOCUS_RELEASE_WINDOW_HOURS` (24 h), which is right for a box that lacked a tool and
might gain it — but a ONE-BOX-PER-PASS goal ("one unit per box per pass") has a box
whose unit is DONE, and a done unit does not stop being done at 24 h. So
`reducer_selection_policy.locus_release_boxes_durable` reads one stronger signal: a
`locus` entry whose `at` is the goal's NEWEST release entry across ALL kinds, with
the goal's `last_modified` not newer than it, means that box's release was the goal's
last word — its unit is done there. `score_goal` emits it as the sparse row/brief key
`locus_durable_boxes`, and `worker_execute._walk_drop` drops such a row on that box
with NO expiry, counted in the census as `locus_durable_released_skipped`. The hold
lifts when the goal's TEXT changes (a `last_modified` strictly newer than the entry:
the release write bumps last_modified to its own `at`, so it does not lift it); an
absent or unparseable `last_modified` fails open to the windowed read alone. Per box,
as the windowed hold is: every other box may take the goal at once.

The vocabulary is duplicated in exactly two places, `_REASON_KINDS` in
`core/scripts/aspirations-release.sh` and `RELEASE_REASON_KINDS` in
`mind_api/src/endpoints/aspirations_write.py`. They are pinned equal by an
AST-based parity test (`core/scripts/tests/test_release_reason_kind.py`), because
a shell/daemon constant pair otherwise drifts silently — the wrapper would refuse
a token the daemon accepts, or forward one it drops. The act tokens are the same
kind of pair, `_ROLE_ACTS` in the wrapper and `ROLE_RELEASE_ACTS` in
`core/scripts/reducer_selection_policy.py`, pinned by the same test file.

#### Claim Protocol (Goal Lifecycle)

World goals MUST be claimed before execution to prevent duplicate work across agents.
Agent-queue goals are single-agent, so a claim is not required for mutual exclusion —
but they DO carry claims when one is taken (g-306-238), and a claim that is taken must
be released with `--source agent` or it outlives the session.

| Step | Script | When |
|------|--------|------|
| **Claim** | `aspirations-claim.sh <goal-id>` | Before Phase 4 execution (world goals) |
| **Release** | `aspirations-release.sh <goal-id> --source {source} --reason "<why>" --reason-kind <token>` | On execution failure, infrastructure failure, goal revert, or session end |
| **Complete-by** | `aspirations-complete-by.sh <goal-id>` | On a recurring goal's verified completion, called inside `iteration-close.sh` verify (Phase 5); a non-recurring goal's terminal status write already clears the claim, so Phase 5.3 makes no completed call |

**Rules:**
1. `goal-selector.py` skips goals claimed by another agent — claims are respected at selection time.
2. Claim is atomic **with respect to a DIFFERENT agent** — if another agent
   claimed first, the script exits non-zero. On conflict, re-enter the selection
   loop. **Claim exclusion is AGENT-scoped, NOT session-scoped** (g-115-3176):
   the endpoint's conflict test is `existing != agent_name`, so a claim from a
   different *session of the same agent* falls through as an idempotent no-op
   and BOTH sessions believe they hold an exclusive claim, with no warning to
   either. Do NOT read "claims prevent duplicate execution" as "only one session
   can be working a goal" — that assumption is false today. Observed live
   2026-07-25: two sessions of the same agent held one world goal 16 minutes
   apart; the second was still doing reconnaissance when the first completed the
   goal, one write away from creating duplicate credentials in an external
   service. Wasted work is the mild failure mode; duplicate production side
   effects are the real one. **If you run a second session of an agent that is already
   running autonomously, treat claims as advisory and verify by hand before any
   irreversible action.**
3. Claim-clearing invariant: any transition to a terminal status (`completed`,
   `skipped`, `expired`, `decomposed`, `superseded`), AND each successful cycle
   of a recurring goal via `complete-by`, clears `claimed_by` and `claimed_at`.
   Only `pending`, `in-progress`, `blocked` goals may carry a live claim.
   Enforced in the daemon's `complete_by` and `update_goal`, and in `aspirations.py cmd_update_goal`.
4. Session boundary: release all held claims at session end (consolidation/handoff).
   Release query filters `--goal-status pending,in-progress,blocked` as defense
   in depth — terminal goals should already be claim-free per Rule 3.
5. Self-heal: `aspirations-clear-stale-claims.sh [--dry-run]` sweeps any residue
   left by past writers. Idempotent; zero-effect when no residue exists.
6. **Claiming session identity** (`claimed_by_sid`, g-115-3176): a claim records
   the SID of the claiming session alongside `claimed_by`.
   `aspirations-claim.sh` sends `&sid=$MIND_SID` (hook-injected into every Bash
   call); the daemon stamps `goal["claimed_by_sid"]` — but ONLY when supplied, so
   a take-back or a legacy caller never erases the holding session's identity.
   This makes a same-agent cross-session collision **diagnosable** (compare
   `claimed_by_sid` against your own `$MIND_SID`).
7. **Session-scoped claim exclusion** (g-115-3176, landed): `claim` returns
   **409 `same_agent_other_session`** when the holder is a DIFFERENT session of
   the same agent that is positively confirmed to be this agent's LIVE
   autonomous runner (`running-session-id` match + fresh `runner-heartbeat`
   mtime vs `runner_heartbeat.stale_minutes`). Unchanged: different-agent
   take-back, same-session re-claim (idempotent no-op), legacy sid-less claims,
   and takeover of a **dormant** holder — which is logged to history/changelog
   as `cross-session take-over from dormant <sid>`. The runner always wins:
   an observer session cannot take a goal from the live loop, but the loop can
   take one from a dormant observer.

   **Fresh-claim window** (g-115-8090): a claim by another session of the same
   agent that is younger than `_FRESH_CLAIM_GRACE_S` (300 s, `aspirations_write.py`)
   is refused with the same 409 whatever the probes say. The claim record reaches
   another box before the holder's heartbeat and in-flight row do, so the probes
   read a Body as dormant exactly when it has just claimed (five measured
   double-claims, 3 to 32 s apart). First writer wins inside the window; a
   genuinely dormant holder is taken over once its claim is older. The take-over
   ledger row (`claim-cross-session-takeover`) carries `context.displaced_claim_age_s`:
   after a daemon restart, a row below 300 is the window failing. A claim that
   fails on the lock (`write_failed`, "Could not acquire lock") now ends with a
   lock-free read of the goal (`status`, `claimed_by`, `claimed_by_sid`,
   `claimed_at`), so a caller can tell a goal a peer holds from one that was only
   contended.

   The probe **fails open on every ambiguous path**, and that asymmetry is
   load-bearing (same reasoning as
   `.claude/rules/check-team-state-before-silent.md`): a FRESH heartbeat is
   positive evidence of life, but a STALE one is ambiguous — an idle session
   and a broken heartbeat writer are indistinguishable, and a live agent has
   been observed reading 59h stale. So the REFUSAL is gated on freshness and
   the ALLOW is never gated on staleness. A wrong allow permits only what was
   already possible; a wrong refusal would wedge the goal for every session of
   the agent.
8. **`release` / `complete-by` WARN, never refuse** (g-115-3176 outcome 5):
   invoked by a session that does not hold the claim, both apply the operation
   and return a `warnings` entry naming the holding SID (also stderr). They must
   NOT refuse: `stranded-claim-sweep.py --apply` releases claims left by DEAD
   sessions and therefore always runs from a non-holding session, so a refusal
   would break that sweep fleet-wide and wedge exactly the stranded goals it
   repairs. The claim side can refuse because the caller can pick another goal;
   the release side cannot, because there is no other path to un-wedge a goal.
   Both wrappers send `&sid=$MIND_SID` — without it the guard is structurally
   dead, which is the original bug's shape. Both also clear `claimed_by_sid`
   along with the claim: a stamp that outlives its claim would mislabel the next
   sid-less claimer with the previous holder's session.

   **The one exception is a worker Body's release** (g-115-12306). Sent with
   `X-Mind-Body-Role: worker` (`aspirations-release.sh` forwards `BODY_ROLE`)
   from a session that does not hold the claim, a release is SKIPPED: nothing is
   written, the answer carries `"released": false` and a warning, and the
   wrapper clears only the worker's own `in_flight_bodies` row and checkpoint. A
   worker never needs to give back a claim it does not hold, and its end-of-unit
   release used to clear the claim of the session that had taken the goal over
   (g-335-1718, 2026-10-09). The recovery sweeps are unaffected: none of them
   sends the worker role.
9. **An ended claim leaves a trace** (`displaced_claims`, g-374-18448): `release`,
   a recurring close and the take-back of another agent's stale claim list the claim
   they end (session, `claimed_at`, `ended`; the newest 5 are kept). The merge lets
   the older of two live claims stand, but not over a record that lists it as ended,
   so a copy that never saw the end cannot bring the claim back. A new path that ends
   a claim and leaves the goal open calls `_list_displaced_claim` before it pops the
   claim fields.

#### Claim Expiry (Straggler Mitigation)

Claims have a configurable timeout (`multi_agent.claim_timeout_hours` in `aspirations.yaml`,
default 4 hours). If a claim is older than this threshold, `goal-selector.py` treats it as
expired — the goal becomes eligible for other agents to claim.

This prevents indefinite blocking when a claiming agent's session crashes or ends without
releasing. Based on ["Language Model Teams as Distributed Systems"](https://arxiv.org/abs/2603.12229)
Finding 5: decentralized teams mitigate stragglers via dynamic work reallocation.

**A worker Body that is still working its goal keeps it past the timeout (g-375-42).** A
sibling Body's claim does not expire while ALL of these hold: its per-SID
`in_flight_bodies` row names the goal and has a readable `claimed_at`, and its own
body-heartbeat carrier (`session/body-heartbeat-<SID>.json`) is at most 100 min old (or, for
a Body its provider is refusing, whose carrier records the reset it named, that reset is at
most 100 min behind now: g-115-12841) and not in a closed state. The selector skips such a
goal and the claim endpoint refuses its take-over, on ONE predicate:
`core/scripts/gates/body_hold.py`. Any failed condition (no
row, no carrier, a stale or closed carrier) lets the claim expire exactly as above. The
expiry is aimed at dead sessions; a live Body on a 6-17 h goal is not a straggler.

**An assistant session that is still at work keeps its goals too.** No carrier keeps them for it:
it has none, or an observer's (written when it starts while the agent runs), or the closed one of
its worker life. Its claims are renewed instead: the hook after each tool call starts
`seat-claim-renew.py` at most every 30 minutes (5 after a pass the store gave no answer to), which
sends the claim endpoint `renew=1` for each goal the session holds whose claim is over 60 min old.
That form moves `claimed_at` and nothing else, and answers 409 `not_holder` to any session but the
holder. A session that stops calling tools renews nothing, and its claims lapse as above.

**The age of a hold is not a condition (g-115-12671).** A live Body keeps its goal however
long it has held it: a cap that released at 24 h, then 48 h, took g-369-369 from a Body
26 h 25 m in that completed it 44 minutes later. Past `MAX_BODY_HOLD_HOURS` (48 h) the hold
is FLAGGED, not ended: the watchdog's `BodyHoldCapProbe` files one `Investigate:` goal per
hold naming the goal, the holder sid and the age, and the claim stays until an agent acts
on that goal (releases it, or closes the goal as still progressing). The accepted
trade-off: a Body that is stuck but still heartbeating keeps its goal until then.

**A goal another session completed is not the holder's to finish (g-115-12671).** The hold
predicate reads a Body's own claim, so it cannot see a SECOND session take the goal over and
the FIRST complete it: the taker's row outlives the goal's open status. The taker's side reads
the goal itself. `goal-store-resolve.py --goal <id> --source <store> --sid <session>
--completed-elsewhere` answers rc 0 only when the single-goal read of the store of record
shows `status: completed` and a `completed_by_sid` that is not the caller's (the daemon's
first-wins stamp, written bare where `$MIND_SID` is dashed, so sids compare without dashes or
case). Two callers: worker-loop Phase 3.4 (stop before the capture lanes) and
`iteration-close.sh` `_refuse_completed_elsewhere` (refuse the close before any gate or write,
so the first closer's record is never signed over; a drained close is exempt). Every other
answer passes, so the check removes a double close and never blocks one it cannot prove. It
runs at those phase boundaries; a nudge that interrupts a Body in the middle of a long command
is not built (g-115-12744).

**A RECURRING goal this session already closed is not closed again (g-115-14548).** A recurring goal
reads `pending` after every close, so the status test above never sees its close, and a second
`iteration-close.sh --phase verify` reached complete-by and advanced `achievedCount`, `currentStreak`
and `lastAchievedAt` again (one pass counted twice: measured offline at origin/main, and on four
recurring goals in the field). With no claim time known, `--completed-elsewhere` now answers from the
record alone: a pending recurring goal with no claim stamp, `completed_by_sid` this session,
`outcome_class` stamped and `lastAchievedAt` inside its interval (`interval_hours`, else
`remind_days` x 24, else 24: the selector's own reading) is `completed-by-self` with
`repeat_close: true`, and `_refuse_own_landed_close` refuses the second close (rc 3) before any gate or
write. A new occurrence is claimed first, so its claim stamps turn the arm off; a half-run close has no
`outcome_class` and stays retryable. The arm is opt-in (`repeat_now`, passed by
`--completed-elsewhere` only), so `--still-mine` never reads a prior close as the current unit's.

**Every completed close records its path (g-378-19169).** `closed_via` is `worker`, `reducer` or
`session` (an assistant or reader session), from `core/scripts/close-path.sh`, the one
detection `iteration-close.sh` also reads. The store clients send it as `X-Mind-Close-Path`, and
the daemon stamps it on the write that closes: update-goal's move to `completed`, a complete-by that
closes a goal or a recurring cycle, a goal filed already completed, and a recover-recurring
retirement. It names the writer of the
close, not the executor (`executed_by_sid`). On a recurring goal it describes the last cycle; on a
reopened goal it is void until the next close. Absent or null means no path was sent: never read it
as `reducer`. Aged eviction drops it with the record (`evicted_by_closer_role` keeps only the role).

### Cross-Aspiration Dependency Enforcement

The `blocked_by` field on goals resolves **globally** across all active aspirations (both
world and agent queues). If `g-170-03` has `blocked_by: ["g-168-06"]` where `g-168-06` is
in a different aspiration, the block is enforced — `g-170-03` will not appear as a candidate
until `g-168-06` is completed or decomposed.

**An id that both queues hold means the waiting goal's own queue.** Every queue numbers its
goals itself, so `g-001-01` can name two goals. In `blocked_by` and `depends_on` it names the
one in the waiting goal's own queue, and the other queue's only when its own has none. The
selector and everything that clears a wait read it this way (`dependent-unblock.sh`,
`delivery-recheck.py`, `dependency-timeout-check.py`). A goal can't wait for the other queue's
goal of an id that its own queue holds too.

This prevents temporal consistency violations (Finding 3 of the distributed systems paper)
where an agent starts work before its cross-aspiration dependencies are met.

### Agent Queue Scripts (operate on `agents/<agent>/aspirations.jsonl`)

| Script | Purpose | Stdin |
|--------|---------|-------|
| `agent-aspirations-read.sh --active` | Return active agent aspirations | — |
| `agent-aspirations-read.sh --active-compact` | Compact active agent aspirations (no descriptions/verification) | — |
| `agent-aspirations-read.sh --id <id>` | Return one agent aspiration by ID: live store first, then silently the ARCHIVE, so a hit shows existence, not location (guard-7484@ayoai-mind) | — |
| `agent-aspirations-read.sh --summary` | Compact one-liner per agent aspiration | — |
| `agent-aspirations-read.sh --archive` | Return archived agent aspirations | — |
| `agent-aspirations-read.sh --meta` | Return agent aspirations metadata | — |
| `agent-aspirations-add.sh` | Validate + append new agent aspiration | JSON |
| `agent-aspirations-update.sh <asp-id>` | Validate + replace agent aspiration | JSON |
| `agent-aspirations-update-goal.sh <goal-id> <field> <value>` | Update single goal field in agent queue | — |
| `agent-aspirations-add-goal.sh <asp-id>` | Validate + append goal to agent aspiration | JSON |
| `agent-aspirations-complete.sh <asp-id>` | Mark agent aspiration completed + archive | — |
| `agent-aspirations-retire.sh <asp-id>` | Mark agent aspiration retired + archive | — |
| `agent-aspirations-meta-update.sh <field> <value>` | Update agent aspirations metadata field | — |
| `agent-aspirations-archive.sh` | Sweep completed/retired agent aspirations to archive | — |

Scripts validate JSON schema before writing. On validation failure: exit non-zero with error.

### Under the Hood

Both script families delegate to `aspirations.py` with a `--source {world|agent}` flag.
Agent wrappers pass `--source agent`; world wrappers use the default (`world`).
Goal-selector reads from BOTH queues and tags candidates with `source: "world"` or `source: "agent"`.

### Source Routing Protocol

When `goal-selector.sh` selects a goal, its output includes `"source": "world"` or
`"source": "agent"`. This field tells downstream skills which queue the goal belongs to.

**Rules:**
1. **Propagate source to all script calls**: Append `--source {source}` to every
   `aspirations-*.sh` call when operating on the selected goal's aspiration.
   When source is `"world"` (default), `--source` may be omitted.
2. **Same-queue for child operations**: Goals spawned during execution (blocker-unblock,
   investigation, idea) go to the same queue as the parent aspiration.
3. **Compact data includes source**: `load-aspirations-compact.sh` returns data from
   both queues. Each entry has a `"source"` field. Use the aspiration variable's
   `.source` field for routing (e.g., `{asp.source}`, `{target_asp.source}` — match
   whatever variable name is in scope, not a hardcoded `asp`).
4. **Cross-queue exception**: Creating a goal in a different queue than the parent is
   valid but must use the explicit target script (no `--source` passthrough).

## Archival Rules
- Completed/retired aspirations move from live → archive via `aspirations-complete.sh`, `aspirations-retire.sh`, or `aspirations-archive.sh`
- Archive file is append-only — never modify archived records
- Live file stays small (only active aspirations)
- `max_active` cap enforced by evolve phase: if over limit, complete lowest-priority/oldest first
- **Recurring goal protection (data layer enforced):**
  - `aspirations-complete.sh` and `aspirations-retire.sh` **refuse** aspirations with recurring goals (exit 1 with BLOCKED message). Use `--force` to override.
  - `aspirations-archive.sh` (sweep) auto-recovers such aspirations to `active` status and resets corrupted recurring goals to `pending`.
  - `aspirations-update-goal.sh` **blocks** setting `status=completed` on recurring goals. Use `complete-by` for cycle tracking.
  - `recompute_progress` excludes recurring goals from completion counts. Summary shows `+ N recurring` suffix.
  - `recompute_progress` also emits `progress.fan_out_ratio` = `total_goals / initial_goal_count` (2 dp), recomputed on every goal add/update. `initial_goal_count` is the non-recurring goal count stamped once at aspiration creation (daemon `add` endpoint in `mind_api/src/endpoints/aspirations_write.py`; idempotent — never overwritten). `fan_out_ratio` is `null` when `initial_goal_count` is absent (aspiration predates the metric — added 2026-05-15; no inferred backfill of legacy aspirations) or `0` (growth ratio from an empty seed is undefined). Interpretation: ≈1.0 = specced upfront; >1.5 = discovery-heavy / fanned-out (Charlie/Zeta-shaped work). **Dual-mirror invariant:** the `progress` dict shape in `recompute_progress` (`core/scripts/aspirations.py`, whose body is `_goal_census.derive_progress`) and `_recompute_progress` (`mind_api/src/endpoints/aspirations_write.py`) MUST stay identical — changing one without the other desyncs the CLI and daemon write paths. The merge path calls the same `derive_progress` (`coordination_merge._merge_aspiration_record` re-derives `progress` on the merged record, never taking a side's — g-306-532), so there is no third copy.
  - These guards prevent LLM drift from killing recurring goals by archiving their parent aspiration.
  - **Retiring a recurring GOAL on purpose (g-115-11537):** the recovery net reopens any goal shaped `status=completed`, `recurring=false`, `interval_hours` set, `lastAchievedAt` set (the rb-295@ayoai-mind corruption shape), and a goal merge can resurrect cleared keys onto a retired goal, so clearing keys alone is not durable. The durable recipe sets the marker the recovery predicates honour: `aspirations-update-goal.sh --source <world|agent> <goal-id> retired_at "<ISO timestamp>"`, together with `recurring=false` and `status=completed` (or `expired` with an `outcome_note`, guard-1031@ayoai-mind). A non-empty `retired_at` takes the goal out of `find_shape_recurring_corrupted` (`core/scripts/aspirations.py`) and `_find_shape_recurring_corrupted` (`mind_api/src/endpoints/aspirations_write.py`), both pinned by `core/scripts/tests/test_shape_recurring_retired_marker.py`; an empty or absent marker is still recovered. The merge that resurrects the keys is `g-115-11591`'s, not this note's.
- **Premature-archival protection (data layer enforced):**
  - `aspirations-complete.sh` **refuses** aspirations where any non-recurring goal is not in a terminal status (`completed`, `skipped`, `expired`, `decomposed`, `superseded`). Exit 1 with BLOCKED message listing unfinished goals. Use `--force` to override, or `aspirations-complete-intent.sh` for the intent-satisfaction pathway.
  - `aspirations-retire.sh` **warns** (stderr) when retiring aspirations with unfinished goals, but does not block — retirement is intentional abandonment.
  - `aspirations-archive.sh` (sweep) auto-recovers completed aspirations with unfinished non-recurring goals to `active` status (same pattern as recurring-goal recovery).
  - These guards prevent post-autocompact narrative fabrication from archiving aspirations before their goals are actually done.
  - **Live-aspiration force refusal (g-306-629):** `aspirations-complete.sh --force` also **refuses** (daemon error `force_on_active_aspiration`, HTTP 409, naming the goal ids) an aspiration that is live: a non-terminal goal that is `in-progress` or carries `claimed_by`, or `last_selected` within the last 2 hours. The audited bypass is `--confirm-active "<reason>"` (header `X-Mind-Confirm-Active`; the reason is echoed in the response warnings). Pinned by `core/scripts/tests/test_complete_force_active_aspiration.py`. Origin: a force-complete of a selected, claimed aspiration landed with no guard to stop it.
- **Resurrection reconcile (data layer enforced, 2026-08-16 — rb-8064@ayoai-mind / guard-4066@ayoai-mind):**
  - The live store's own-cloud merge (`coordination_merge.merge_aspirations`) is a UNION by aspiration id, so a record removed from the live file by complete/retire/sweep comes back PRISTINE from any box still holding it (goals `pending`, no `outcome_note`, no `last_modified`). Measured 9 of 29 live aspirations also present in the archive; 8 were resurrected retirements (7 cross-world `asp-xw-*` stubs).
  - `aspirations-archive.sh` (sweep) runs the reconcile FIRST: a live goal the archive already holds terminal, while the live copy is non-terminal, unclaimed and not modified after the archive's `retired_at`/`completed_at`, gets the archive's disposition back (status + outcome fields, stamped `resurrection_reconciled_at`); when nothing post-dates the archive the aspiration is re-archived by the same sweep. A recurring stale copy is judged by the same test but applied differently: it is not pristine (its streak and schedule fields went stale on their own), so it adopts the archived twin whole with `recurring` forced false, because a copy left recurring would trip the sweep's recurring-goal recovery (above) and un-archive the lane (g-115-13424). A live goal that is already terminal is settled history and never counts as post-archive work, even when eviction removed it from the archive row. A live non-terminal goal the archive never saw, a claim, or a newer `last_modified` is post-archive work and keeps the aspiration live untouched. Predicate SSOT: `core/scripts/_aspirations_resurrection.py`; read-only detector: `core/scripts/aspirations-resurrection-scan.py` (verify-learning `no-resurrected-aspiration-live`).
  - **Guards (g-306-627, 2026-11-06):** the pair test cannot tell a stale copy from an archive row that is itself the mistake. A force-complete of the ACTIVE asp-115 wrote a completed row beside the live aspiration, and 2,488 of its goals (68 of them recurring monitors) paired with `skipped`/`superseded` twins that were the retirement's own auto-disposition, not a decision about any goal. So `assess()` in the predicate refuses (a) a WHOLESALE re-application, more than `WHOLESALE_PAIR_LIMIT` (100) pairs on one aspiration (the largest other archived row holds 89 goals): `wholesale-alive` when the live copy shows work after the row at full resolution (`last_selected` later than the row's, or a claimed/in-progress goal; the scan reads PASS and names it), `wholesale-pristine` when it does not (the scan reads FAIL and a person decides); and (b) overwriting a recurring copy that has work since the row when no OTHER live aspiration holds that goal id open, which would leave the lane with no monitor. The scan also FAILs a goal id open in two live aspirations (`DUPLICATE HOMES`; settle with the `rehome-goal` endpoint, never by deleting a copy). A completed archive row beside an ACTIVE live aspiration is therefore a state the sweep leaves alone: revert or retire explicitly. `count_completed_goals` counts an aspiration id once per queue, at the larger tally.
  - "Append-only" above means records are never DROPPED from the archive; a row IS replaced by id when its aspiration is archived again, and that replace UNIONS goals (`_archive_replace_row`) — the archive is the last home of a terminal goal record (eviction re-homes nothing), and a resurrected snapshot can carry fewer goals than the row it supersedes. `complete`, `complete-intent` and `retire` upsert (never append a second row for an id).
- **A reopen survives the goal merge (data layer enforced, 2026-11-19 — g-115-15270):**
  - The same merge settles each goal in `coordination_merge._merge_goal`, where a status in the merge's terminal set (`completed`, `skipped`, `expired`) dominates a non-terminal one, so a copy that never saw a close cannot revert it. On its own that rule also put the close back over deliberate reopens. So an update-goal writer that moves a goal that is not recurring out of any of the five terminal statuses stamps `reopened_at`, and when two copies carry different stamps, the copy with the newer stamp decides the merged status: a close made on a copy that never saw the reopen loses to the reopen. Equal stamps, or none on either copy, keep the terminal-set rule. Neither rule applies to a recurring goal: it is never stamped, and the merge keeps the status of its base copy (the newer `last_modified`).
  - Field rules, the two writers, malformed stamps and the rollout window: `goal-schemas.md` § Reopen Stamp Field.
- **A blocker edge survives the goal merge (data layer enforced, 2026-11-24 — g-115-15406):**
  - The stale-blocker cascades drop a finished goal from its dependents' `blocked_by` and leave their `last_modified` alone, so the base pick of `coordination_merge._merge_goal` could not order an amended copy against its stale ancestor, and a merge put a removed blocker back (measured: 161.5 s after the removal). Every writer of `blocked_by` or `blocked_since` now stamps `amended_fields[<field>]` in the same mutation, and when two copies carry different stamps for a field the copy with the later stamp decides it, absence included. Equal stamps, or none, keep the base pick.
  - Field rules, the writers, what is left to the base pick and the rollout window: `goal-schemas.md` § Per-Field Amendment Stamps.

## Intent-Satisfied Closure

The framework measures BOTH goal completion (*what did we do?*) AND intent satisfaction
(*what did we achieve?*). When an aspiration's `motivation` has been met by already-completed
goals but trailing goals are blocked on external factors or turned out unnecessary, the
intent-satisfaction pathway allows archival without per-goal completion of the remainder.

**Pathway:** `aspirations-complete-intent.sh <asp-id>` reads an `intent_satisfaction` JSON
block on stdin and atomically (a) validates evidence, (b) transitions trailing goals listed
in `superseded_goal_ids` to `status=superseded`, (c) persists the block on the aspiration,
and (d) archives the aspiration via the normal completion gate.

### `intent_satisfaction` schema (aspiration-level field)

```yaml
intent_satisfaction:
  claimed_at: ISO-8601            # auto-stamped by script (do not supply)
  evidence_goal_ids: [goal_id]    # completed goals whose outcomes map to motivation
  rationale: string               # >=40 chars, must quote motivation text
  superseded_goal_ids: [goal_id]  # non-recurring, non-terminal goals being mooted
```

### Validation (structural, script-enforced — not LLM-trusted)

1. **Evidence cardinality**: `len(evidence_goal_ids) >= max(scope_min, min(ceil(0.5 * non_recurring_goal_count), qualifying))`, where `qualifying` counts the non-recurring goals rule 2 can accept (completed, with non-empty `verification.outcomes`). The `min()` cap (g-115-4164) keeps the gate satisfiable when outcome coverage is under half: cite every qualifying goal. When `qualifying < scope_min` the script refuses outright (`cannot be intent-closed`) and more evidence ids cannot help; retire the aspiration or close it normally instead. Scope floors in `core/config/aspirations.yaml` under `intent_satisfaction.min_evidence_by_scope` (sprint=2, project=3, initiative=5).
2. **Evidence quality**: every evidence goal must exist in this aspiration, be non-recurring, have `status=completed`, and have non-empty `verification.outcomes`.
3. **Superseded goals**: must exist in this aspiration, be non-recurring, and be currently non-terminal. No goal may appear in both `evidence_goal_ids` and `superseded_goal_ids`.
4. **Post-supersession closure**: after applying supersession, every non-recurring goal must be in terminal status. If any remain, the command exits non-zero.
5. **Rationale length**: >=40 chars.
6. **Rationale-motivation token overlap**: rationale must share at least one 4+ char token with `motivation`, forcing the LLM to quote the intent text rather than paraphrase freely.

### New goal terminal status: `superseded`

`superseded` is distinct from `skipped` (abandoned), `expired` (past deadline), and
`decomposed` (broken up). It means the goal was mooted by aspiration-level intent
satisfaction — the aspiration's outcome made this work unnecessary. The trailing-goal
transition can ONLY happen via `aspirations-complete-intent.sh`; `aspirations-update-goal.sh`
rejects direct `status=superseded` writes to keep the evidence gate enforceable.

Superseded goals carry a `superseded_by_aspiration: <asp-id>` backref for trajectory
analysis. Goal-selector's `completion_pressure` scoring treats `superseded` as terminal —
zombie aspirations that close via this pathway stop distorting priority signals automatically.

## Aspiration-Level `deadline` Field

An aspiration MAY carry an optional top-level `deadline` field — an ISO-8601 date
(`YYYY-MM-DD`) naming a fixed external deadline for the whole aspiration (e.g. the
ARC Prize 2026 final-submission clock, `2026-11-02`). It is distinct from a goal's
`resolves_by`/`deadline`: it applies to every goal under the aspiration without each
goal having to restate it.

```yaml
deadline: "2026-11-02"   # optional ISO-8601 date; omit when the aspiration has no fixed external deadline
```

**Consumption (goal-selector `deadline_urgency`, g-318-04):** when a candidate goal
has no own `resolves_by`/`deadline`, the scorer inherits its aspiration's `deadline`
(`goal.get("resolves_by") or goal.get("deadline") or asp.get("deadline")`). The
urgency ramp is:

| Days until deadline | `deadline_urgency` raw |
|---|---|
| <= 1 | 3 |
| <= 3 | 2 |
| <= 7 | 1 |
| <= 30 | 0.5 |
| <= 90 | 0.25 |
| > 90 or unset | 0 |

The long-horizon steps (0.5 at 30d, 0.25 at 90d) let a fixed deadline create gentle
prioritization pull months out — enough to bias selection toward deadline-bound work
without overriding near-term urgency (3/2/1) or `priority` weight. Omitting `deadline`
leaves scoring byte-identical to the pre-g-318-04 behavior (the inherited value is
`None`, so `remaining` is `None` and `deadline_urgency` is 0).

**Deadline floor (g-115-11004):** the ramp above is a scoring TERM, and a term can be
outweighed: `directive_boost` is an unclamped sum of directive weights, so a goal due
tomorrow could rank behind a directive-boosted goal with no date. A goal's OWN
`resolves_by`/`deadline` (never the inherited aspiration one) that is 0 to
`deadline_floor.window_days` days out (default 1; a past date never counts) therefore
also lifts the goal above the whole pool, for HIGH and MEDIUM, non-recurring,
agent-executable goals this Body can claim (`apply_deadline_floor`; config block
`deadline_floor` in `aspirations.yaml`). The post-sort policy hoists yield to a held
row. A goal with no own deadline in the window is scored byte-identically.

**Risk-answer floor (g-306-718):** a goal that answers a line of the program risk list
whose state is trouble (`risk-lines.md`) is lifted above the pool the same way, for
agent-executable goals this Body can claim (`apply_risk_answer_floor`; config block
`risk_answer_floor` in `aspirations.yaml`). It is applied before the deadline floor, so a
goal due within its window and a goal whose merge turn is open still rank above it. The
strategic-focus and owned-redetection hoists yield to a held answer; the reducer-only floor
does not. With no list, or no line in trouble, every goal is scored byte-identically.

## Aspiration-Level `follow_on_aspiration` Field (g-353-161)

An aspiration that carries a non-empty `closing_set` MAY additionally carry an
optional top-level `follow_on_aspiration` field — the id of the lane where new
work for this domain belongs after the set froze (the protocol's follow-on
lane). Core keys the file-time routing check on the two GENERIC fields only —
`closing_set` + `follow_on_aspiration` — and names no lanes; which lane is the
follow-on is a world decision recorded on the lane itself.

```yaml
closing_set: ["g-326-01", ...]        # the frozen set (world-filled; see the closing protocol)
follow_on_aspiration: "asp-NNN"       # optional; the lane the routing gate moves new filings to
```

**Consumption (daemon `add_goal`, g-353-161):** when a goal is filed into an
aspiration that has BOTH a non-empty `closing_set` AND a `follow_on_aspiration`,
the filing is closing work only if it IS a closing-set member or it carries the
guard-7084@ayoai-mind rule-2 escape line
(`WHICH CLOSING-SET OUTCOME THIS UNBLOCKS: <goal-id> outcome <n>` in its title
or description). Any other filing is REROUTED — the goal is created in the
follow-on lane, the response is 200 with a loud `CLOSING-LANE REROUTE` warning
naming both lanes, and `aspirations-add-goal.sh` re-emits that warning to
stderr. If the follow-on lane does not exist in the store the filing is
REFUSED with 400 `closing_lane_no_follow_on` (the goal is not lost; the lane's
field or the target is wrong). A lane with a `closing_set` but NO
`follow_on_aspiration` is outside the gate: there is no destination named, so
the check is a no-op and the sweep-time enforcement keeps covering it. Moves
(`aspirations-move-goals.py`) never route through `add_goal` and are therefore
never refused by the gate.

## Aspiration-Level `filing_freeze` Field (g-353-13630)

An aspiration MAY carry an optional top-level `filing_freeze` object: a date-bound
freeze on NEW filings into that lane. Core keys the check on this one generic field
and names no lane and no origin; which lane is frozen, until when and what stays
exempt are world decisions recorded on the lane itself.

```yaml
filing_freeze:
  until: "YYYY-MM-DD"              # required: the FIRST day the freeze no longer applies
  exempt_recurring: true           # optional, default false: a recurring goal stays in the lane
  exempt_origin_heads: ["<head>"]  # optional, default []: a goal whose origin_signal head is listed stays
```

**Consumption (daemon `add_goal`, g-353-13630):** a filing aimed at a lane whose
freeze is in force, and which no exemption covers, is RE-HOMED: the goal is created
in the live aspiration flagged `triage_inbox: true` (found by the flag, never by id;
the lowest id when several are live), the response is 200 with a loud
`FILING-FREEZE REROUTE` warning naming both lanes and the end date, and
`aspirations-add-goal.sh` re-emits it to stderr. The check runs inside the add lock
after the closing-lane check and before the goal id is allocated, so the id comes
from the destination lane's sequence. Creation is never refused (intake invariant
I2) and the goal's status is untouched: the intake gate has already chosen it from
the origin head, so a detection-lane filing stays `pending` in the inbox. The head
is the part of `origin_signal` before its first `:`, read AFTER the origin-signal
gate, which rewrites an unregistered head from the title: list registered heads.

The freeze is inert, and the filing stays in the lane it named, when `until` has
passed (silent: the freeze is self-expiring, so its last day needs no cleanup), when
the field is malformed (not an object, `until` missing or not a date because an
undated freeze would never end, an exemption key of the wrong type), or when no
live aspiration carries `triage_inbox: true`. The last two are LOUD: a
`FILING-FREEZE NOT APPLIED` warning names the lane and the fault. Set or clear it
with `aspirations-update.sh <asp-id> filing_freeze '<json object>'` or `null`.

Two entry points do not route through this check by construction: moves
(`aspirations-move-goals.py`) are not filings, and the post-decompose routing audit
appends its Investigate goal directly (`_file_routing_audit_investigate`).

## Self-Generated Aspirations: `supply_evidence` and the aspiration-supply gate

An aspiration the agent invents for itself — the all-blocked B2 → create-aspiration
from-self path, complete-review replacement
generation — is the one class of record where the writer had no external signal
and every incentive to fill an empty queue. The daemon's add endpoint runs
`core/scripts/gates/aspiration_supply.py` (gate id `aspiration-supply-gate`,
g-357-82 / g-357-83) on every aspiration BEFORE the per-goal gates. It fires when
`origin_signal` contains any of `idle_supply.gated_origin_patterns`
(`all_blocked`, `all-blocked`, `idle_fallback`, `blocker_pattern`,
`constraint-aware`, `successor`, `replacement`, …) or when `motivation` is
successor-shaped ("Replace(s) completed X with Y") under ANY origin — a
replacement for completed work is self-generated by construction, and stamping
it `user_directive` is an origin misattribution the gate refuses. User-directed
and board-derived aspirations return `gated: false` and are untouched.

Aspiration-level fields (all optional on user-directed records, REQUIRED on
gated ones):

```yaml
supply_evidence:
  gap: string       # >= 40 chars — what is MISSING, concretely (file, node, capability, user-visible outcome).
                    # NOT the queue itself: "no active aspiration/goal for X", "the agent identity lacks X",
                    # "needs a refresh", "nothing is assigned to X" are refused (gap_self_referential)
  needle: string    # >= 30 chars — what the user can do or see once this lands
  needle_by: date   # YYYY-MM-DD — the calendar moment the user needs it by (a fixture, a deadline, a
                    # cadence's next tick); REQUIRED while idle_supply.require_needle_by is true,
                    # refused when in the past (needle_undated / needle_expired)
  checked: [string] # >= 2 entries that EXIST: asp-/g- ids in the store, tree node keys,
                    # files under world/ meta/ agents/ or the project root, msg-/rb-/guard-/sig-/pq- ids,
                    # hypothesis ids (YYYY-MM-DD_slug). URLs and category labels are not referents.
created_at: ISO     # stamped by the add endpoint (setdefault — transplant callers keep their own)
created_by_agent: s # stamped from the request's agent header; both feed the daily cap
```

Checks, in order (all must hold): `origin_misattributed`, `supply_evidence_missing`,
`gap_unspecified` / `needle_unspecified`, `needle_undated` / `needle_expired`
(`needle_by` missing, not a date, or already past — a self-generated aspiration is
worth filing only when the user needs it by a moment that has not gone by; a
calendar-blind candidate is the one the idle path manufactures), `referents_unverified`,
`blocker_as_gap` (the motivation's first sentence or the gap is blocker-shaped — "X is
human-blocked / awaiting approval / until access is restored"; a blocked lane is a
reason to wait, not to build adjacent work; `Unblock:`-titled aspirations are exempt
because they target the blocker itself), `gap_self_referential` (the gap or the
motivation's first sentence names the QUEUE as the gap — "no active aspiration for
X", "the agent identity as Y has no dedicated aspiration", "needs a refresh",
"nothing is assigned to" — an empty queue is the designed idle state, not a gap;
`Unblock:` exempt for the same reason), `overlaps_active` (≥ `overlap_threshold` of
the candidate's distinctive tokens already belong to an ACTIVE aspiration → file goals
under it), `overlaps_archived` (same against a completed/retired one, allowed only
when that id is in `checked`), `overlap_delta_missing` (the cited archived twin must
be NAMED in `gap`, and `gap` must state what it delivered AND what is still missing
since its `completed_at` — "asp-009 completed, needs refresh" is a re-file, not a
delta; the g-357-87 fixture is the 2026-09-03 asp-026/asp-009 pair), `daily_cap`
(`max_self_generated_per_agent_per_day`), `no_goals`
(`min_goals`, default 1 — an aspiration filed without a first verifiable goal is a title, not work:
the selector has nothing to pick and the loop stays all-blocked). Path referents resolve from the
world, meta, project and agent roots AND tree-relative (`intelligence/foo.md` → `world/knowledge/tree/intelligence/foo.md`).
Refusal shape: HTTP 400 `{"error": "aspiration_supply_blocked", "gate":
"aspiration-supply-gate", "gate_output": {failures[], overlaps[], remedy}}`.

Override: `aspirations-add.sh --override-supply "<why>"` (header
`X-Mind-Override-Supply`; `--override-all` fans into it) — audited to
`world/aspiration-supply-overrides.jsonl` and to the bulk ledger. Reserved for
user/operator-directed re-filing; the from-self path never overrides.
Pre-flight the same evaluator on a candidate with
`echo '<json>' | py -3 core/scripts/aspiration-supply-gate.py --output human`
(rc 0 pass / 1 block / 2 usage). Thresholds: `core/config/aspirations.yaml`
→ `idle_supply`. Tests: `core/tests/gates/test_aspiration_supply_gate.py`
(replay of the deployment portfolio that motivated the gate),
`mind_api/tests/test_runtime_aspiration_supply_gate.py` (daemon wiring).

### Closure rule: the needle, not the goal count (g-357-86)

The creation gate's twin runs at CLOSE. A record carrying `supply_evidence.needle`
may not be archived because its goals are terminal: measured 2026-09-03 on a
downstream deployment, asp-025 and asp-027 were each filed under the creation gate
with a real needle, given one goal, and archived through the plain all-goals-terminal
path ~75 min after creation, needle unmet, no intent block — churn that read as
supply. `POST /v1/aspirations/complete` (and `complete-intent`) now run
`aspiration_supply.evaluate_close` (gate id `aspiration-supply-close-gate`) after the
unfinished-goals guard; `force=true` does NOT bypass it. Refusal: HTTP 400
`{"error": "aspiration_needle_unmet", "gate": "aspiration-supply-close-gate",
"gate_output": {failures[], checks, remedy}}`. Records without a needle (user-directed)
are untouched (`gated: false`).

The closer has three honest exits, and the remedy text names each:
(a) the needle is NOT met → file the next goal toward it
(`origin_signal: parent_aspiration:<asp>`) and leave the aspiration open;
(b) the needle IS met → `aspirations-complete.sh <asp> --needle-satisfied < needle.json`
with `{"statement": "<how the delivered work gives the operator what the needle names, in
its own terms (>= close_min_statement_chars)>", "artifacts": ["<file path / tree node key /
board post id that EXISTS and that the operator uses — never a goal id>"]}` — stamped on
the archived record as `needle_satisfaction` with `claimed_at`;
(c) the needle is moot → `aspirations-retire.sh` with the reason.
Checks are on CONTENT, not presence (rb-10045@ayoai-mind): `needle_unaddressed` (no block),
`needle_statement_short`, `needle_statement_disjoint` (< `close_min_shared_tokens`
distinctive tokens shared with the needle), `needle_artifact_unverified` (nothing named
resolves via `verify_referent`, or only goal ids were named). On the intent path the
validated block's `rationale` is the statement and no artifact is demanded (that path
already requires ≥ N completed evidence goals). Override:
`--override-supply-close "<why>"` (header `X-Mind-Override-Supply-Close`;
`--override-all` fans in) — ledgered to `world/aspiration-supply-overrides.jsonl` with
`kind: close`. Tests: `core/tests/gates/test_aspiration_supply_close_gate.py`,
`mind_api/tests/test_runtime_aspiration_supply_close_gate.py`,
`mind_api/tests/test_wrapper_aspirations_complete_needle.py`.

## Project plan: the `plan` block and the plan check (g-306-718)

A plan block looks like this (`adds_to` is optional; `meanwhile` is needed only while a line in `leans_on` is in trouble):

```json
"plan": {"done_when": "<what is true in the world when this is finished; a goal carries it as an outcome>",
         "seen_by": "<who reads the result, or what runs on it>",
         "leans_on": ["<line id of the program risk list>", "<or 'nothing: why'>"],
         "adds_to": ["<line this project's own work makes worse>"],
         "meanwhile": "<what the project does while a line it leans on is in trouble>"}
```

A project or an initiative is filed with a `plan` block on the aspiration record. A sprint needs none,
and a record with no `scope` is not checked. The block is the planning answer written down, so the next
reader, or a script, can check it:

| Field | What it says |
|---|---|
| `done_when` | One sentence: what is true in the world when this is finished (merged, deployed, read by what uses it), not "the goals are closed". A goal must have it as an outcome. |
| `done_goal` | Optional: the goal that carries `done_when` when the wording differs. Its position (1 is the first goal) or the start of its title. |
| `seen_by` | Who reads the result, or what runs on it, in the place where it is in use. |
| `leans_on` | What must stay true meanwhile that no goal of the plan provides. Each entry is a line id of the program risk list (`rl-...`), one full sentence for a dependency the list does not hold yet, or `nothing: <why>`. |
| `adds_to` | Optional: lines this project's own work makes worse. |
| `meanwhile` | Needed when a line in `leans_on` is in trouble now: what the project does until the line is back inside its limit. |

Check it before filing: `bash core/scripts/aspiration-plan-check.sh --output human <<'JSON'`, then the aspiration JSON,
then a line `JSON`. Give it as a quoted here-document, never inside `echo '...'`: an apostrophe in a title ends that
quote and the check never starts. Exit codes: 0 pass or not checked; 3 would block, the only verdict; 2 the check did
not run (usage, unreadable input, an unexpected error). Any code other than 0 or 3 (a crash exits 1) means the check did
not run: fix the call and run it again, and never read it as a pass or as a block. It reads the risk list as it stands now and refuses: a
project with no plan; a `done_when` no goal carries; a line id the list does not have; a project that leans on a
line in trouble and says nothing about the meanwhile; a project whose own work adds to a line in trouble (it
waits; one a person directed (its `origin_signal` reads as `user` to `_goal_source.infer`) is filed, with a note). Where the world has no readable risk list the line ids are
not checked, and the output says so.

`--children` checks a decomposition (decompose Step 5.7). Stdin:
`{"parent": <goal>, "children": [<goal>, ...], "carried_by": {"<n>": "<child>"}, "withdrawn": {"<n>": "<why>"}}`,
where `<n>` is the 1-based position of an outcome of the parent. Every outcome of the parent is said by a child's
outcome, pointed at a child, or withdrawn with a reason; every child has an outcome of its own.

`--leans` lists what the open projects of the world queue lean on and add to, line by line, and the dependencies
they name that the list does not hold (`unlisted`): the input for the next derivation of the list
(`risk-lines.md` "Deriving the lines").

Settings: `plan_check` in `core/config/aspirations.yaml`. A carrier is found by shared words
(`gates/aspiration_supply.tokens`): the check finds a missing carrier, it does not judge a good one. The two
skills run the check (create-aspiration Step 5.8, decompose Step 5.7); the daemon does not enforce it when a
record is written.

## Goal-ID Argument Convention (unified)

Every script in this repo that takes a goal ID accepts ALL of these flag forms
interchangeably, regardless of which form the script's docstring shows:

```
<script>.sh --goal g-115-03        # canonical flag
<script>.sh --goal-id g-115-03     # alias of --goal
<script>.sh --goal=g-115-03        # equals form
<script>.sh --goal-id=g-115-03     # equals form
```

Bare positional `g-NNN-NN` ALSO works on the 6 scripts whose underlying API is
positional (see list below) — that's their natural argument handling, not a
normalizer feature. For the 6 flag-API scripts, an explicit `--goal`/`--goal-id`
flag is required.

**Recommended canonical form for new pseudocode:** `--goal <id>`. Reads identically
whether the script's underlying API is positional or flag-based and removes the
LLM cognitive load of remembering which scripts use which style.

### Why dual-accept exists

Historical: 6 data-layer scripts (`aspirations-claim.sh`, `-release.sh`,
`-complete-by.sh`, `-update-goal.sh`, `agent-aspirations-update-goal.sh`,
`goal-completion-evidence.sh`) take a positional `<goal-id>`. 6 orchestration
scripts (`iteration-close.sh`, `predicate-eval.sh`, `utilization-feedback.sh`,
`background-jobs.sh`, `pending-agents.sh`, `meta-impk.sh`) take `--goal` (and
`meta-impk.sh` historically used `--goal-id`). Within a single loop iteration the
LLM bounced between three styles. The dual-accept normalizer removes that
friction without breaking any pre-existing call site.

### Implementation

`core/scripts/_goal-arg-normalize.sh` — a sourceable shell library. Each of
the 12 wrappers above sources it with `GOAL_NORMALIZE_TARGET={positional|--goal|--goal-id}`
to declare its underlying API. The library reads `$@`, extracts the goal value
from any of the four flag forms, and rewrites `$@` into the target form before
the script reaches its parse logic. Adding a new goal-id-accepting script
requires only:

```bash
GOAL_NORMALIZE_TARGET=--goal source "$CORE_ROOT/scripts/_goal-arg-normalize.sh"
```

inserted before the script reads its arguments.

### What dual-accept does NOT do

- It does NOT inspect bare positional values. The earlier draft auto-detected
  `^g-[0-9]+-[0-9]+$`, but that broke `iteration-close.sh --summary "g-NNN-NN"`
  by hijacking the summary value as a goal id. Single source of truth: the goal
  id arrives via an explicit flag, OR via the script's own positional contract.
- It does NOT change the underlying Python script's API. Wrappers still forward
  the canonicalised form to Python via `--goal`/`--goal-id`/positional as before.
- It does NOT guard against malformed goal IDs — that validation happens in the
  Python layer.
