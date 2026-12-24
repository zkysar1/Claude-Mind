# Domain Hooks — How Core Pseudocode Reaches Into `world/`

## Purpose

The cognitive core (`core/`, base skills under `.claude/skills/`, rules under
`.claude/rules/`) must stay domain-agnostic per `.claude/rules/domain-free-examples.md`.
But many loop phases need to run domain-specific work: commit-and-push after a
code change, refresh a user-signal snapshot before goal selection, pull outcome
metrics after a state update.

This file documents the three patterns the framework uses to bridge core→world
without embedding domain details into core files, and names the four canonical
*hook slots* that Pattern B provides.

Anti-pattern to avoid: hardcoding `bash world/scripts/<script>.sh` or
`world/conventions/<file>.md` inside core or base-skill pseudocode. Core pseudocode
never names a specific world artifact directly — it names a slot (category/intent)
that the world fills.

## The Three Patterns

### Pattern A — Two-Tier File (used by `/verify-learning`)

Core owns both a *framework* file and a *template* file; world owns the lived
file that extends the template.

- Hard-read in core: `core/config/<feature>.md` (framework)
- Hard-read in core: `core/config/<feature>-domain-specific.md` (template with
  `<!-- Example -->` comments, seeded into world on init)
- Conditional-read: `world/<feature>.md` IF it exists (agent-discovered content)

Seeding: `init-world.sh` seeds (or references) the template into the world file;
the agent grows the world file over time through normal operation.

Canonical example: `.claude/skills/verify-learning/SKILL.md` Step 1 reads three
files — `verification-checklist.md`, `verification-checklist-domain-specific.md`,
and `world/verification-checklist.md` (the last one existence-gated).

When to use: domain customization is *additive checks/rules on top of a generic
foundation*, and the foundation lives in core.

### Pattern B — Existence-Gated Hook Slot (used by pre/post-execution)

Core names a *slot* by filename convention. The world fills the slot with a
convention file. Core pseudocode loads the convention via `load-conventions.sh`
and gates execution on the file existing in `$WORLD_DIR/conventions/`. Missing
file = silent no-op.

Canonical shape (mirror this exactly in new hook-slot call sites):

```
Bash: load-conventions.sh <slot-name> → IF path returned: Read it
# Procedural convention — gate on file EXISTENCE, not load status.
Bash: source core/scripts/_paths.sh && test -f "$WORLD_DIR/conventions/<slot-name>.md" && echo "exists"
IF exists:
    Follow each Step in the convention
ELSE:
    # No domain convention for this slot (fresh agent). Nothing to do.
```

Seeding: `/start` Phase C0.5 does **per-slot existence detection** — it checks
each canonical slot independently (`pre-execution.md`, `post-execution.md`),
not whether `world/conventions/` has any `.md` file at all. For each missing
slot the framework default template (`core/config/templates/<slot>-default.md`)
is ALWAYS installed by construction via `cp` — framework invariants
(`/verify-learning` Section DC: Step 1.5 → 1.75 → 2 ordering, fresh-eyes
wiring, `--author $MIND_AGENT` filter, step count ≤ 12) are guaranteed
without depending on the bootstrap-time LLM to reproduce the contract. The
user is then optionally offered to append domain-specific steps under a
`## Domain Additions` header at the bottom of each file. Worlds may also
grow new hook slots on-demand through replay/reflection — convention
changes are tracked in `world/conventions/convention-changes.jsonl` for audit.

The per-slot detection model replaced an earlier whole-directory short-circuit
that skipped seeding any time `world/conventions/` contained ANY `.md` file:
worlds that had `efs-session-paths.md` but no `post-execution.md` silently
inherited zero canonical-slot behavior. The template-based default means a
fresh world satisfies the structural verify-learning checks on day one,
without depending on the LLM-of-the-day to reproduce the contract.

When to use: the hook runs a *procedural sequence* (may invoke world scripts,
read world state, post to boards), and whether it runs at all is a domain
choice. Most new core→world coupling belongs here.

### Pattern C — Forged-Skill Registry (used for capability bridges)

Core describes an *intent* in natural language. A forged skill registered in
`world/forged-skills.yaml` matches the phrase via its `triggers:` list and
handles the intent. Missing trigger = intent silently unhandled (core should
have a Tier-3 fallback).

Reference: `.claude/rules/forged-skill-resolution.md`.

Canonical shape:

```
Notify the user about <event>.
(Check world/forged-skills.yaml for a skill whose triggers match
"notify the user" and invoke it with a short subject and message. If no
matching skill is registered, fall back to a `participants: [agent, user]`
goal via aspirations-add-goal.sh.)
```

Seeding: `/forge-skill` creates the skill when a capability gap surfaces; the
forged skill's SKILL.md is the unit of encapsulation.

When to use: the bridge is a *discrete capability* an agent might acquire at any
time (notification, build trigger, deployment), and the shape of the capability
varies across domains. A hook slot would be too rigid; a new base skill would
be too permanent.

## Pattern Selection

| Question | Answer routes to |
|---|---|
| Does core need a foundation that world extends? | Pattern A |
| Does core need to run a *procedural sequence* defined by the domain? | Pattern B |
| Does core need to invoke a *discrete capability* the domain may or may not have? | Pattern C |

Default for *new* core→world coupling: Pattern B. It is the cheapest to add
(one new slot name + an existence-guarded block + a world .md file), survives
fresh worlds without breakage, and evolves through the replay/reflection path
the framework already has.

## Canonical Hook Slots (Pattern B)

| Slot name | Consumer (core) | Purpose | Default template | Seeded by |
|---|---|---|---|---|
| `pre-execution` | `.claude/skills/aspirations-execute/SKILL.md` Phase 3.9 | Domain pre-checks before goal execution (e.g., pull latest, curriculum gate) | `core/config/templates/pre-execution-default.md` | `/start` Phase C0.5 — per-slot detection; always `cp` template (installed by construction), optional domain additions appended under `## Domain Additions` |
| `post-execution` | `.claude/skills/aspirations-execute/SKILL.md` Phase 4.2 | Domain post-execution steps (e.g., run tests, commit-and-push) | `core/config/templates/post-execution-default.md` | `/start` Phase C0.5 — per-slot detection; always `cp` template (installed by construction), optional domain additions appended under `## Domain Additions` |
| `signal-refresh` | `.claude/skills/aspirations-precheck/SKILL.md` Phase 0.5.0-pre | Refresh user-signal inputs before goal scoring | none (no canonical default) | On-demand — create `world/conventions/signal-refresh.md` when the domain has a signal source to scan. `/start` C0.5 prints an informational note about this slot. |
| `outcome-observation` | **Primary: `core/scripts/iteration-close.sh` `do_state_update` (bash, fires on every deep close).** Secondary: `.claude/skills/aspirations-state-update/SKILL.md` Step 8.12 (LLM path, only when that sub-skill is invoked directly — iteration-close bypasses it). Both route through `core/scripts/outcome-observation-run.sh`, which is the audited entry point; Step 8.12 skips if that wrapper's box-local log already names this goal. **Naming only the Step 8.12 path is what let this slot rot (g-115-4879): the bash caller invoked the collector DIRECTLY, so the collector ran and `outcome-metrics.yaml` stayed fresh while the audit log `core/logs/outcome-observation-runs.jsonl` was ABSENT on two boxes — a healthy OUTPUT concealing a dead hook, with the audit layer that would expose it being exactly what the shadow path skipped.** | Pull business-layer outcome metrics (commits, CI, service health) after state update to detect process-vs-outcome divergence | none (no canonical default) | On-demand — create `world/conventions/outcome-observation.md` when the domain has measurable outcomes beyond goal-completion counts. `/start` C0.5 prints an informational note about this slot. |
| `commons-retrieval` | `core/config/execute-protocol-digest.md` Step 4a (after Step 4 retrieval) | Retrieve from a SHARED cross-world knowledge commons, so goal execution builds on what other agents/worlds already learned instead of re-deriving it. The producer is fired by `core/scripts/retrieve.sh` on every goal-scoped retrieval and receives `MIND_GOAL_RUN` in its environment (see Per-run keys below). | none (no canonical default) | On-demand — create `world/conventions/commons-retrieval.md` when the domain participates in a shared commons. A world that shares nothing simply has no file, and Step 4a is a silent no-op. |
| `goal-generation-brief` | `.claude/skills/generate-domain-goals/SKILL.md` Phase 0 | Domain context pack for supply-side goal generation: target work_class, lane table, personas, journey stages, product-surface locations, quality-metric stores, routing pins, supply thresholds (high_water_mark / batch_cap), known ground truths from prior verification passes | none (no canonical default) | On-demand — create `world/conventions/goal-generation-brief.md` when the domain wants periodic goal generation; the skill prints creation instructions and no-ops gracefully when absent. Feedback path: the skill's Phase 6 brief-refresh (direct edit + `convention-changes.jsonl` ledger entry, `source: "generation-run"`) — verified ground truths from each run flow back into the brief so the next run does not inherit stale premises. |
| `notify-transport` (**executable slot** — `world/scripts/notify-transport.sh`, not a `.md`) | `core/scripts/notify_dispatch.py` (`notify-user.sh`) step 4 — the FRAMEWORK notification chokepoint. Every "notify the user" intent, from any skill or script, funnels through the dispatcher, which runs the routing gate ("can the fleet handle it?"), the prior-outreach gate ("has ANY agent in ANY world already told him?", ledger `world/notifications-sent.jsonl`), the payload builder, and only THEN this slot; it records the send afterwards. | The domain's answer to "what does notifying the user physically mean" — email, SMS, chat, webhook. Contract: payload JSON on stdin; env `NOTIFY_DISPATCHED=1`, `NOTIFY_CATEGORY`, `NOTIFY_GOAL_ID`, `NOTIFY_AGENT`; exit 0 = accepted by the transport, non-zero = failed. The slot must ONLY deliver — every check already ran in core, and another deployment's slot would not have them. Run via `bash` (an own-cloud pull does not preserve `+x`). | none — a world with no slot gets `rc 5 (no transport configured)` from the dispatcher and the caller falls back to a pending question / participant goal (notify-user Step 4). | On-demand — the domain writes `world/scripts/notify-transport.sh` wrapping its transport. A domain transport script that agents might still call DIRECTLY should re-enter the dispatcher when `NOTIFY_DISPATCHED` is unset (`printf '%s' "$PAYLOAD" \| bash core/scripts/notify-user.sh --payload-stdin`), so no caller can route around the checks. Decision + directive: user 2026-08-16/17 ("I want the framework to want to notify the user, and double-check before that notifying happens; each deployment figures out what 'notify user' is — a text message, or email"); g-115-6451 / g-115-6461. |
| `digest-cost` (**executable slot** — `world/scripts/digest-cost.sh`, not a `.md`) | `core/scripts/completion_digest.py` (`completion-digest.sh`, the user-facing fleet digest emailed by agent-completion-report Phase 5.5) — "Spend" card. | The domain's answer to "what did this cost" — cloud bill, inference/API spend, subscriptions — for a reader who wants it next to what got done. Contract: no stdin; env `DIGEST_SINCE`, `DIGEST_NOW` (ISO), `DIGEST_AGENT`; prints ONE JSON object on stdout: `{"headline": str, "tiles": [{"label","value","sub"}], "lines": [str], "note": str, "as_of": str, "stale": bool}` — every key optional; exit 0. Must finish in 60s and never prompt. Read cached snapshots rather than calling billing APIs live (a digest is built on every report cadence). One exception is bounded: a snapshot already past the slot's own stale cutoff may be refreshed ONCE through the producer's own gated script, inside a hard cap that leaves the whole slot under 60s, failing soft to the stale card with a line saying why (`DIGEST_COST_REFRESHER=off` disables it; g-374-289: a producer cadence cannot bound the age a reader sees, because the overrun of its interval is unbounded). Run via `bash` (own-cloud pulls do not preserve `+x`). | none — no slot, non-zero exit, or unparseable output ⇒ the Spend card is simply omitted (the digest never fails on cost). | On-demand — the domain writes `world/scripts/digest-cost.sh`. User directive 2026-08-17 ("I would like that addition — what costs, both infra and external api llm calls?"). Provider billing APIs typically need admin-scoped credentials the fleet does not hold; the slot should say what it can measure and name what it cannot, rather than omit silently. |
| `run-domain-tests` (**executable slot** — `world/scripts/run-domain-tests.sh`, not a `.md`) | `core/scripts/run-full-suite.sh` domain block (every full-suite run, half recorded as `domain`), and `core/scripts/domain-suite-gate.py` from `iteration-close.sh do_verify` on every `status=completed` close, both roles (g-353-75). | Run the DOMAIN test population — `$WORLD_PATH/scripts/tests` plus the `.sh` units pytest cannot collect — under one exit contract: 0 = all non-quarantined files passed, 1 = at least one real red; stdout/stderr pass through. The gate runs it only when a code file under `scripts/` is newer than the goal's claim, pins `STORAGE_BACKEND=local` (guard-955@ayoai-mind), bounds it at 1500 s (a timeout fails open; kept under the 30 min a backgrounded close gets from its caller), and refuses the close on a collection error or on a red NOT in the box's baseline — `world/domain-suite-baseline.json`, the failing set of the previous run, seeded by the first run and ratcheted down as reds get fixed, so a red that predates the gate never refuses a close (`--override-domain-suite "<why>"` → `world/domain-suite-overrides.jsonl`). A unit the pull sweep cleared after the runner planned it is read from the runner's output, not its rc: the `[N/M] FAIL <file> (rc=N)` header, the unit's own lines behind a six-space `| ` prefix, and the closing `Failed (NOT quarantined — real reds):` list are the contract (g-115-13808, `gone_units` in the gate); when the interpreter's only line is that it could not open the unit's own file and the deletion record holds the path as deleted, the unit is VANISHED, not a red. A runner that changes those shapes loses that reading and the unit counts as a red again. | none — a world without the hook is a supported configuration: run-full-suite records `ran=false`, and the gate falls back to `python -m pytest -q` with cwd=`scripts/` when any `test_*.py` exists there (so a seeded world with tests but no runner is still gated). | On-demand — the domain writes the runner (g-115-3216 wrote the first one); a runner that quarantines known reds must name the tracking goal beside each entry and drop the entry in the commit that fixes it. |
| `inbound-drain` (**executable slot** — `world/scripts/inbound-drain.sh`, not a `.md`) | `core/scripts/inbound-drain-run.sh` (the audited entry point), dispatched every iteration by the always-run precheck battery as lane `inbound-drain` (phase 0.5b.1e). | The domain's answer to "what does draining a queued external instruction mean here" — which spool, which drain script, and **whether this box should drain at all**. The vessel guard is the load-bearing half: a box that mounts EVERY environment's spool (the operator) would otherwise drain many members' instructions into ONE box's queue — the drain working perfectly and doing something badly wrong. Contract: args pass through; ONE JSON object on stdout; exit 0 always. Emits `{"not_a_vessel":true,"reason":...}` when it declines, so absence is never reported as a count of zero. Run via `bash` (an own-cloud pull does not preserve `+x`). | none — no slot ⇒ the runner reports `no-slot` and the lane is a silent no-op, which is the supported fresh-world configuration. | On-demand — the domain writes `world/scripts/inbound-drain.sh` wrapping its own drain. Feedback path: the runner's `unparseable` status is a battery FINDING rather than a swallowed exit-0, so a slot whose output shape drifts from its consumer surfaces on the next iteration instead of reporting clean forever (g-369-150). |
| `post-verify` (**executable slot** — `world/scripts/post-verify.sh`, not a `.md`) | `core/scripts/iteration-close.sh` `do_verify`, on every `completed` or `blocked` close, both roles, after status, `verify_verdict` and `outcome_class` are written (g-335-1709). | Domain steps that need the verify RESULT, which `post-execution` (execute Phase 4.2, before verify) cannot see: e.g. recording the execution's outcome in a shared ledger that joins it to what the execution consumed. Contract: `--goal <id> --status <completed\|blocked> --outcome <deep\|routine> --source <world\|agent>`, plus `MIND_GOAL_RUN` in the environment (the run ordinal, empty when unknown; g-306-643, see Per-run keys below); exit 0 always; print nothing for a goal the slot has no business with, and a WARN line on stderr for every failure. The slot runs inside the close, so it must bound its own runtime. Run via `bash` (an own-cloud pull does not preserve `+x`). | none — no slot ⇒ one `test -f` and nothing else, the supported fresh-world configuration. | On-demand — the domain writes `world/scripts/post-verify.sh`. Feedback path: every non-ok verdict prints a WARN into the close output the loop reads, so a slot that stops working surfaces at the next close that needed it instead of going quiet. |
| `body-standing-release` (**executable slot** — `world/scripts/body-standing-release.py`, run with the Python interpreter, never through `bash`) | `core/scripts/body-claims-release.py` at three moments, each fail-open: a worker Body's `/stop` (step 2 of its worker branch), the FIRST park of THE PARK SEQUENCE (`worker-loop-rare-branches.md`, `--standing-only`) and the reducer's graceful stop (D3.8, `--standing-only --run-end`) (g-378-18648). Asked, never told, with `--standing-only --dry-run` by `worker_execute.py` before it ends a unit or hands an unmoved goal back (`open_runs()`, g-378-17250). | The domain's answer to "what does this session still hold on a shared board that only a live session can honour": a promise one session posted, such as an artifact queued for a billed slot, that a stopped or parked session can no longer answer, so the fleet waits it out. Contract: `--agent A --sid S [--dry-run]`, with `MIND_AGENT` and `MIND_SID` set to the same values. It gives back only what THIS session posted (every Body of one agent posts under one author name, so the post's session id decides), names as `residue` what it must not give back, and reads its own posts back before it answers `released`. Every answer after its board read also carries `open_runs`: one row `{"goal", "post", "why"}` for each run this session announced or started that has no end on the board when the slot answers, so a dry run lists an announced run that a real stop would withdraw. Core reads that list and nothing else about runs: `end-unit` refuses (rc 4) until the note hands the run over, the held-progress hand-back waits `held_progress.OPEN_RUN_KEEP_HOURS` longer, and a full stop writes one line per run on its goal before it releases the claim. A slot without the list changes nothing. Its LAST stdout line is ONE JSON object whose `verdict` is `nothing-held`, `released`, `dry-run`, `residue` or `error`; exit 0, 1 (residue) or 2 (error). It must bound its own runtime: core stops waiting at 240 s and reports `error`. | none — no slot ⇒ `no-slot`, a designed no-op; an unresolved world, an unparseable last line, a timeout or a launch failure ⇒ `error`, which the full stop reports as residue, never as nothing held. | On-demand — the domain writes the slot when its boards carry per-session promises. The slot (world store) and its caller (git) travel by different carriers, so each side is a no-op without the other. |
| `domain-calendar` | `core/scripts/generation_phase_gate.py`, called from `.claude/skills/generate-domain-goals/SKILL.md` Phase 0.5 + Phase 4.6 and `core/config/create-aspiration-from-self-phases.md` Phase A.0b (read by create-aspiration from-self) | **Which work is valid RIGHT NOW.** A domain declares dated phases plus the work categories each phase makes sense in, so the supply-side generation lanes refuse to manufacture work for a phase that has already closed. Same block optionally sets `demand.actionable_types` / `demand.max_unconsumed`, which govern the demand-first ordering (generation defers while unconsumed actionable board posts sit unanswered — consuming demand outranks inventing supply). Machine-readable: ONE fenced ```yaml``` block carrying `phases:`; the gate parses it, so this slot is not prose-only. Note the demand floor keys on post `type`, NOT on a `severity` field — measured 2026-09-02, zero of 12,147 live posts carry `severity`, so a floor keyed on it would be a phantom read (guard-159@ayoai-mind). | none (no canonical default) | On-demand — create `world/conventions/domain-calendar.md` when the domain's work has a phase structure (a season, a release train, a fiscal or campaign calendar). **Absence is the common case and costs nothing**: every entry point fails open, so a world that declares no calendar is ungated. |
| `defer-release-provider` (**executable slot** — `world/scripts/defer_release_provider.py`, imported in-process, never run through `bash`) | `core/scripts/precondition-defer-recheck.py` (the defer re-check sweep, precheck Phase 0.5b.3): a stage after the structured-predicate pass, over the `precondition_unmet:` defers that pass left (no stored predicate verdict, past the age floor, no future `deferred_until`). | The domain's answer to "has the signal this defer waits on already been given, in a form no stored predicate can read" — for example a freeze that a later post on a shared board lifts. Contract: `release_verdicts(goals, context)`; `goals` are COPIES of the candidate records, `context = {"now", "statuses", "board_rows", "pr_state", "checks"}` (`statuses` maps a goal id to its status; `board_rows=None` lets the module read what it needs; `pr_state(repo, pr)` answers `MERGED`, `OPEN`, `CLOSED` or `None` (unknown) from the sweep's controlled pull-request reader; `checks` maps a candidate to `none`, `pass`, `fail` or `unverifiable`, what the sweep's own evaluation of its stored preconditions found); it WRITES NOTHING and returns verdicts `{goal_id, action, defer_reason, note, marker, ...}` with `action` one of `clear`, `note`, `keep`. Core applies them under domain-free guards: a verdict whose `defer_reason` is no longer the goal's is refused; a `clear` first appends `note` to the goal's `progress_note` (once per `marker`, compare-and-set on the field hash) and only then clears the defer, the write carrying the sha256 of the defer text the verdict judged so a defer re-written in between is refused by the daemon and nothing is wiped, and the reply's precondition echo must confirm that the compare ran or the clear is reported `failed` (guard-5505@ayoai-mind); `note` appends and keeps the defer; `keep` is reported. A note or clear that raises marks that one goal `failed` and the sweep goes on. A dry run reports `would_clear` and `would_note` and writes nothing. | none — no module ⇒ the result carries `release_provider.status: absent` and the stage is a designed no-op; a module that cannot be loaded, or raises, is reported as `error: ...` and never stops the structured pass. | On-demand — the domain writes the module. The world's own copy (g-370-12256) reads the hold posts a defer cites against the lift posts that end them on the shared board, clears the defer only when the hold was its sole premise, and notes it when another premise (a freeze, a gate word, another goal, two or more other PRs, words the hold post's opening line does not explain) remains. Reach limits, stated so a green result is not over-read: it never judges a defer with a future `deferred_until` or one younger than the sweep's age floor, a defer that names the hold by words only or without the word hold, or a hold older than the board window it reads; it keys goals by id only; one PR outside the hold's own is read as the goal's subject; and a defer that restates the hold's lift condition in words only the post body carries is noted, not cleared. The same copy also judges a defer that waits in words on a pull request (g-353-13728): it clears it only when every PR named reads `MERGED` and every word of the defer is a merge-wait word or the repository's name, notes it when more is waited for or a PR closed unmerged, and writes nothing for an open, unreadable or unplaceable PR. The module (world store) and the core stage (git) travel by different carriers, so each side is a no-op without the other. |

### Per-run keys (`MIND_GOAL_RUN`, g-306-643)

A shared ledger that keys a row on the goal id alone keeps the first writer per
agent and goal, so a recurring goal records ONE row ever. Two slots therefore
receive the **run ordinal** as the environment variable `MIND_GOAL_RUN`:
`commons-retrieval` (exported by `retrieve.sh` at the draw) and `post-verify`
(exported by `iteration-close.sh` `do_verify` at the close). Both get the SAME
integer for the same run, from `core/scripts/goal-run-number.sh`: a one-off goal
is run 1; a recurring goal draws for `achievedCount + 1`, closes `completed` at
`achievedCount` (complete-by has already bumped it) and closes `blocked` at
`achievedCount + 1`.

- Key a per-run record `<goal-id>-r<run>`.
- It is an environment variable and not an argument on purpose: a hook written
  before it existed rejects an unknown flag, while an unknown variable is ignored.
- **Present but EMPTY means the number could not be computed** (the helper fails
  open). Treat the run as unknown and say so in the hook's output; do not key the
  record on the bare goal id, which is the first-writer-wins key this exists to leave.
- Known limit: a one-off goal that is blocked and later completed is run 1 both
  times, and a blocked recurring run shares its number with the retry after it. A
  first-writer-wins ledger keeps the first of the two, so the hook is where the
  replay is noticed and counted.
- A hook that reports on this contract owes the slot's fail-open bargain (exit 0,
  never block the close) and one more thing: "logged" is not "counted". Keep a
  ledger of report attempts by verdict that a reader can total, so a run of
  failures shows up as a number instead of as scattered WARN lines.

Adding a new slot is allowed and expected — the framework should grow new
hook slots as new kinds of core→world coupling are discovered. Each new slot
must:

1. Be added to the table above with its consumer path and purpose
2. Use the canonical Pattern B shape at the call site (existence-gated
   `test -f "$WORLD_DIR/conventions/<slot>.md"` after `load-conventions.sh`)
3. Fail-open in fresh worlds — missing convention = silent no-op
4. Include a brief block comment at the call site pointing back to this file
5. Have at least one feedback path registered (see Evolution → Mutation
   Sources) — a slot with no mechanism for proposing edits against
   experience is a frozen contract, not a hook

### Targeting Guidance (Which Slot Does a Feedback Proposal Go To?)

Feedback paths that mint convention proposals (`replay` Step 3.5,
`reflect-on-outcome` guardrail promotion, `aspirations-evolve` CONVENTION
HEALTH audit) must decide which slot a new step belongs in. As of this
writing, `reflect-on-outcome` uses a binary `pre vs post` classifier and
`replay` uses a three-way `pre / post / skip`. Neither can target
`signal-refresh` or `outcome-observation`, and the existing ledger
(`convention-changes.jsonl`) shows 4/4 proposals routed to `pre-execution`
as a result. New call-site logic should use the four-way classifier below.

| Proposal nature | Target slot |
|---|---|
| Setup, prerequisite check, resource acquisition, or confidence-lowering step BEFORE a goal runs | `pre-execution` |
| Verification, cleanup, commit, test run, or health record AFTER a goal completes | `post-execution` |
| A new input channel to scan or refresh BEFORE goal scoring (user email, board directive count, external queue state) | `signal-refresh` |
| A new outcome metric to pull from the real world AFTER state update (repo commits, CI pass rate, service health, business KPI) | `outcome-observation` |
| A new EXTERNAL knowledge source to consult while retrieving context for a goal (shared commons, partner-org index, foreign-world store) | `commons-retrieval` |
| None of the above fit cleanly | SKIP — do not force a fit. An unroutable proposal is signal that a new slot may be needed; file an Idea goal to add one. |

**Decision order (check specific before general):** outcome-observation →
commons-retrieval → signal-refresh → post-execution → pre-execution → skip. Treat
`pre-execution` as catch-all only when the proposal is about *preparing a
single goal's execution*, not *refreshing inputs that affect all goals*.

## Directional Context (Not Hook Slots)

Two files shape behavior at every hook but are NOT hook slots themselves:
`agents/<agent>/self.md` and `world/program.md`. They supply *directional context*
— identity ("who am I") and purpose ("why does this world exist") — that
every phase of the loop reads, but they do not expose Pattern B call sites.
Keep them OUT of the canonical hook slot table.

| File | Kind | Evolves via | Read by |
|---|---|---|---|
| `agents/<agent>/self.md` | Agent identity, role, operating principles, agent-provisionable actions | sq-012 spark (after every goal); fresh-eyes-review cadence (every 25 goals); ABC-chain drift; guard-380@ayoai-mind post-notification | Aspiration generation, goal prioritization, gap analysis, evolution |
| `world/program.md` | World's shared purpose, team model, success metrics | `/fresh-eyes-program` periodic local self-audit (every 100 goals); user directives via `/respond` | Aspiration generation, strategic scans, fresh-eyes-review observations, fresh-eyes-program briefing |

A feedback proposal that wants to change identity or shared purpose routes
to `sq-012` (self.md) or `/fresh-eyes-program` (program.md) — not to
`convention-changes.jsonl`. Identity/purpose drift is a different learning
signal than procedural-hook drift and needs a different ledger.

The `/fresh-eyes-program` ritual is the sibling of `/fresh-eyes-review` at
the world-purpose scope: it assembles a briefing from `world/program.md`
plus each agent's `self.md` plus cross-agent portfolio, writes the briefing
to `agents/<agent>/temp/`, and posts a one-line summary to the coordination
board. No email push, no user-approval gate — the user reviews via git log
and tracked signals at their own pace. Cadence parameters live in
`core/config/aspirations.yaml` → `fresh_eyes_program` (goal-count cadence
only).

## Per-Agent Overlay (Future, Not Implemented)

Today, `pre-execution.md` and `post-execution.md` are **world-shared single
conventions** read by `aspirations-execute` for every agent in the world.
There is no per-agent override mechanism. All agents follow the same
pre/post-execution steps.

If per-agent overrides are ever needed (e.g., different agents with different
test suites, deployment lanes, or pre-check requirements), the design path is:

1. **Optional file path**: `agents/<agent>/conventions/<slot>.md` (mirrors the slot
   name from the canonical hook slots table above).
2. **Resolution order**: world-level convention loaded first as base; agent
   overlay file (if present) merged or appended. Missing agent overlay = no
   change (world convention applies as-is).
3. **Implementation effort**: a small change to `aspirations-execute` Phase 3.9
   (pre-execution call site) and Phase 4.2 (post-execution call site), plus
   any other Pattern B hook consumer. After reading the world-level convention,
   check for `$AGENT_DIR/conventions/<slot>.md` and merge if present.
4. **Scope**: applies to all four canonical Pattern B slots (`pre-execution`,
   `post-execution`, `signal-refresh`, `outcome-observation`), not just the
   first two. New slots added to the canonical table inherit the same
   overlay mechanism.

This section is intentionally documentation-only — no code change — per
`.claude/rules/implementation-discipline.md` "no speculative features." The
need has not surfaced in production; when it does, this design path makes the
implementation a fast follow.

*Design path surfaced on 2026-05-19 during the `/start` prompt-defaults
investigation.*

## Convention File Format

A world convention file for a hook slot is a markdown document the LLM reads
and follows procedurally at the call site. Minimum shape:

```markdown
# <Slot Name> Convention

## Purpose
<one or two sentences — what this hook does for this domain>

## When This Fires
<which core phase/step invokes this convention and what context is available>

## Steps
1. <imperative step — may include `Bash: <script>` invocations>
2. <...>

## Fail-Open Policy
<what happens when a step fails — default: log and continue; never abort the caller>

## Downstream Consumers
<which core files read outputs this hook produces, and where those outputs live>
```

The convention may invoke world scripts (e.g., `bash world/scripts/<name>.sh`);
core pseudocode does not — core only invokes the convention.

## Evolution

Convention files under `world/conventions/` mutate over time through three
autonomous feedback paths plus direct user action. Every proposal and
application is recorded in `world/conventions/convention-changes.jsonl` so
the history of *why* a hook's procedure changed is auditable.

### Mutation Sources

| Source name | Skill | Trigger | Initial confidence |
|---|---|---|---|
| `replay-pattern-mining` | `.claude/skills/replay/SKILL.md` Step 3.5 | ≥2 corrected hypotheses share a procedural-gap condition | 0.5 (+0.15 per reinforcement) |
| `reflect-on-outcome` | `.claude/skills/reflect-on-outcome/SKILL.md` (post-resolution) | Single-hypothesis correction promotes an existing guardrail; recurrence check counts similar active guardrails | 0.6 (new); 0.85 (auto-applied on ≥2 similar guardrails) |
| `evolve-health-audit` | `.claude/skills/aspirations-evolve/SKILL.md` Step 3.5c | Active guardrail ranks in the top `convention_learning.promotion_top_n` (default 10) by `utilization.times_active` AND is procedural + universal | 0.7 |
| User directive | `/respond` | User requests convention change | Direct edit + ledger entry |
| Idea / Maintain goal | Normal goal execution | Agent edits a convention as a goal's primary action | Direct edit + ledger entry |

A slot with zero mutation-source coverage is a frozen contract. New hook
slots MUST either route to an existing source (via the Targeting Guidance
classifier above) or register a new source — otherwise they will not
evolve against experience and will drift out of sync with the world.

### Proposal Schema (`convention-changes.jsonl`)

Each line is one JSON record:

```json
{
  "date": "YYYY-MM-DD",
  "type": "add" | "promote_guardrail" | "edit" | "remove",
  "target": "<slot-name>",
  "proposed_step": {
    "title": "...",
    "condition": "IF ...",
    "action": "..."
  },
  "source": "<mutation source name from table above>",
  "source_hypothesis": "<hyp-id or null>",
  "source_guardrails": ["<guard-id>", ...],
  "reinforcement_count": <int>,
  "confidence": <0.0..1.0>,
  "status": "pending" | "applied" | "rejected" | "pending_capacity",
  "applied_date": "YYYY-MM-DD (only when status=applied)"
}
```

### Promotion Gate

`.claude/skills/aspirations-evolve/SKILL.md` Step 3.5d sweeps
`convention-changes.jsonl` on every evolve cadence and advances `pending`
proposals based on thresholds in `core/config/aspirations.yaml` →
`modifiable.convention_learning`:

| Parameter | Default | Bounds |
|---|---|---|
| `auto_apply_confidence` | 0.8 | 0.6 – 1.0 |
| `max_steps_per_convention` | 8 | 4 – 12 |
| `cooldown_goals` | 10 | 5 – 20 |

Promotion outcomes:

- `confidence ≥ auto_apply_confidence` AND target `< max_steps_per_convention`
  AND no overlap with existing step → **applied** (Edit target .md,
  append at appropriate position, retire subsumed guardrails, stamp
  `applied_date`)
- `confidence ≥ auto_apply_confidence` AND target at capacity →
  **pending_capacity** (flagged for user attention)
- Proposed step semantically overlaps an existing step → **rejected**
- Below threshold → stays **pending** until reinforced or manually actioned

Reinforcement bumps confidence by +0.15 per matching proposal from
replay re-mining (same `target` and semantically-similar `proposed_step`).
Proposals that never get reinforced stay pending indefinitely — manual
intervention (user applies, rejects, or files a Maintain goal to edit the
convention directly) closes out stale pending entries.

## Cross-references

- `.claude/rules/domain-free-examples.md` — the core-agnosticism rule this
  convention supports
- `.claude/rules/forged-skill-resolution.md` — Pattern C detail
- `core/scripts/load-conventions.sh` — batch convention loader used by Pattern B
- `core/scripts/_paths.sh` — sets `$WORLD_DIR` used in existence checks
- `world/conventions/convention-changes.jsonl` — mutation audit trail
- `.claude/skills/aspirations-execute/SKILL.md` Phase 3.9, 4.2 — canonical
  Pattern B call sites
- `.claude/skills/verify-learning/SKILL.md` Step 1 — canonical Pattern A site
