# Goal Scoring Script Access

Goal selection scoring is implemented by `core/scripts/goal-selector.py` with exploration noise.
The script computes 17 deterministic criteria plus 1 stochastic criterion (`exploration_noise`)
scaled by the developmental stage's epsilon. The LLM never computes goal scores — the script
handles all arithmetic. The LLM reads the ranked output and applies metacognitive assessment
(Phase 2.5), which may override.

| Script | Purpose | Stdin |
|--------|---------|-------|
| `goal-selector.sh` | Score and rank unblocked goals | — |

Output: JSON array sorted by score descending. Each entry:
```json
{"goal_id": "g-001-01", "aspiration_id": "asp-001", "title": "...", "skill": "...",
 "category": "...", "score": 8.7,
 "breakdown": {"priority": 3.0, "deadline_urgency": 0, ..., "exploration_noise": 0.42},
 "raw": {"priority": 3, "deadline_urgency": 0, ..., "exploration_noise": 0.73},
 "exploration_params": {"epsilon": 0.19, "noise_scale": 3.0, "noise_weight": 0.57}}
```

All backed by `core/scripts/goal-selector.py` (Python 3, PyYAML optional).

---

# Goal Verification Schema (Unified)

Goals use a unified `verification` field that replaces the legacy `desiredEndState` +
`completion_check` pair. Both old and new formats are accepted (backward compatible).

```yaml
# NEW format (preferred for all new goals):
verification:
  outcomes:        # Human-readable success criteria (replaces desiredEndState)
    - "L2 knowledge node exists for identified domain"
    - "Node has at least 1 source article"
  checks:          # Machine-verifiable conditions (replaces completion_check)
    - type: file_check
      path: world/knowledge/tree/_tree.yaml   # `target` is accepted as an alias
      condition: exists                       # exists | not_exists ONLY — other text is unevaluable
    - type: not_machine_checkable             # a criterion no predicate can test: LLM-verified in Phase 5
      condition: "Has at least one L2 node registered"
  preconditions:   # What must be true before execution (mixed form — see below)
    - "Root domain node exists (from g-001-00 or bootstrap)"   # string: LLM-evaluated
    - type: file_exists_after                                  # dict: selector-evaluated
      id: pc-tree-seeded
      path: "world/knowledge/tree/_tree.yaml"
      after_ref: "git:HEAD~1"

# LEGACY format (still accepted, auto-mapped):
desiredEndState: "At least one L2 node exists..."   # → verification.outcomes[0]
completion_check:                                    # → verification.checks[0]
  type: file_check
  target: world/knowledge/tree/_tree.yaml
  condition: exists
```

`verification.outcomes` = what success looks like (for spark checks, aspiration assessment).
A store write a WORKER Body may perform is one whose target file an outcome NAMES (basename
or path; `worker_execute.py deliverable-write`, g-115-5582). To make a tree node or
convention row a goal's deliverable, name the file in `outcomes`; an unnamed store write is
encoding and stays reducer-only.
`verification.checks` = how to verify it (for Phase 5 completion, Phase 0 auto-detect).
`verification.outcomes_agent_leg` (optional) = the agent-side subset of `outcomes`
for a `participants: [agent, user]` collaborative goal. When present and all its
entries are met, Phase 5 verify recognizes "agent leg complete, user leg pending"
as a valid terminal state and closes the goal without inventing closure
justification for the user-gated outcomes (US-04 / g-305-04). Omit on agent-only
goals — `outcomes` alone governs them. The sibling `user_leg_scope` field (see
Participant-Based Goal Routing below) names what the user leg requires.
`verification.preconditions` = what must be true before execution. Supports two forms
side by side — all must pass (AND semantics):
  - **String** — natural-language condition, evaluated by the LLM in
    aspirations-select Phase 2.2 (soft judgment calls).
  - **Dict with `type`** — structured predicate, evaluated mechanically in the
    goal-selector COLLECT filter by `core/scripts/predicate.py`. See
    [preconditions.md](preconditions.md) for the three v1 types
    (`file_exists_after`, `command_succeeds`, `goal_completed_after`), the
    `after_ref` grammar, and the auto-clear deferral flow.
`verification.verification_hint` = advisory text suggesting what machine checks to consider when
creating a goal. Present on templates with `checks: []`. Read during goal creation to prompt
the agent to populate `checks` with concrete machine-verifiable conditions. Not enforced —
Phase 5 Verification Escalation handles empty-checks goals structurally.

---

# Closure Evidence Table (g-375-05)

A goal closed `completed` carries, in its `outcome_note`, one row per verification
outcome. A row states either a MEASURED value and where it came from, or that the
outcome was not met and which goal carries it:

```
OUTCOME 1: MET — <measured value>. Source: <command + output excerpt | path | store key | sha | the two timestamps>
OUTCOME 2: NOT MET — <what is missing>; deferred to <goal-id>
```

**Name the delivery mechanism the store actually uses (g-382-398, decided 2026-12-20).**
An outcome about a GOVERNED STORE file (`world/`, `meta/` → `.mind-data/world`,
`.mind-data/meta`) must name **own-cloud push** as its delivery evidence, never a git
commit or `git diff --stat`. The whole `/.mind-data/` tree is git-ignored by design
(`.gitignore:223`; the same statement in `governed-store-write-classes.md` § "How to
classify a store": git never merges any of it, reconciliation is own-cloud's, **not**
git's), so no commit can name such a file and a git-commit clause is unsatisfiable by
construction. A tracked-framework-file outcome (`core/`, `.claude/`, `CLAUDE.md`) is the
opposite case and DOES name its commit and sha. When a goal's outcome is authored,
choose the clause from the file's store class before writing it; a Body that inherits a
git-commit clause for a store file should measure the own-cloud delivery instead and say
so in the row, rather than closing NOT MET against an unreachable mechanism.

- `<n>` is the 1-based index into `verification.outcomes`. For a collaborative
  goal's agent-leg close (the note says `agent-leg-complete`), it indexes
  `outcomes_agent_leg` instead.
- A separator (`:`, an em/en dash, or a spaced hyphen) must follow the number or
  its optional `(restatement)`. The status comes first after it, and it is exactly
  `MET` or `NOT MET` (`UNMET` is read as `NOT MET`). PASS, DONE and similar words
  are refused, not ignored.
- A row runs until the next `OUTCOME` line or the first blank line. Keep a row's
  evidence directly under it. An append sentinel (`[appended:<marker>]`) and a
  worker Body's `Auto-signed:` line also end a row and are not part of it.
- A row headed `OUTCOME <n> (corrected): ...` that comes LAST for `<n>` replaces
  every earlier row for `<n>`, a malformed one included. That is how a stored note
  is fixed in place (see "Which note it reads").
- Narrative, tests and "not this goal" sections may follow the table. The gate
  reads only the rows.

**The gate.** `core/scripts/closure-evidence-gate.py`, logic in
`core/scripts/gates/closure_evidence.py`. It runs in `iteration-close.sh` do_verify
before the status write, the one place both the worker (Phase 4a) and the reducer
(Phase 5) close through. aspirations-verify Q1 runs the same command earlier. On a
MET row it refuses:

- a row with no concrete token (no digit, path or backticked command);
- a path this box can resolve that does not exist where a reader looks: the STORE
  for a governed path (`world/`, `meta/`, `agents/`), local disk for a framework
  path, a directory, or a machine-local path;
- a store claim (own-cloud, S3, "the store", backend-cat) that the store does not
  back. A machine-local path (session scratch, `temp/`, `.history`) can never back
  one;
- a row answering an outcome that carries a time bound (`within 30s`), or stating
  an approximate interval (`~5s`), that cites fewer than two timestamps (clock,
  ISO or epoch).

It never refuses over a path it cannot resolve (a product repo, another host, an
endpoint), nor over a governed path when it cannot open the store and the file is
not on this box: that is unknown, not absent, so it warns. It exempts a row that
asserts absence (removed, deleted, `exists: false`) from the path check. A NOT MET row must say
`deferred to <goal-id>`, and one goal it names from that phrase to the end of the
line must be live and not the goal itself. Live means open: `pending`,
`in-progress`, `blocked` or `candidate` (`CARRIER_STATUSES`). A parked goal holds
what is left, except what the owner asked for (this goal's own ask, or a piece that came to
it: `inherited` under Owner-ask provenance below). That exception is not this gate's: the
residual gate (`gates/residual_work.py`) refuses such a close.
Each row is checked on its own (g-375-162), because
the residual gate asks only that some carrier in the whole note be live. A
carrier the gate cannot look up is a warning. A NOT MET row numbered past the goal's
declared outcomes is checked the same way (g-115-13725): it names a gap whichever
outcome it numbers. A MET row past them only warns, and so does any row past a
collaborative goal's agent leg, where the user leg waits on a person that no goal id
can carry. Recurring goals, and goals with no outcomes, are not checked.

**Which note it reads** is the one that lands: `--outcome-note-file` if given (it
replaces the record's note), else the record's `outcome_note` (a close never
overwrites it), else the close's `--summary`. So once a note is on the record,
fix it in place: append one corrected row per failing outcome with
`goal-field-append.sh`, then re-run the same close. The refusal, its JSON line
(`remedy`) and the verify pre-flight print that command filled in, and when a
NOT MET row has no live carrier, the `aspirations-add-goal.sh` command that files
one (origin `residual:<goal-id>`, MEDIUM, so it parks; when the goal holds what the owner
asked for, that origin commits it). Rewriting the whole note
still works: re-run the close with `--outcome-note-file <file>`. That file
REPLACES the note, and a replacement far shorter than a long note is refused
(`field_shrink.py`), so put the rows first and keep the note's current text below
them. A new `--summary` is never written. For a false refusal, pass
`--override-closure-evidence "<why>"` to iteration-close.sh. It is logged to
`world/closure-evidence-overrides.jsonl`.

**A worker's note rides the status write (g-374-495).** A worker passes the narrative it
wrote as `--narrative-file` (worker-loop Phase 4a), a fourth source for the note above.
The close runs `closure-evidence-write.sh --stage-file` on it. That producer makes every
decision it makes on a direct write (never-clobber, recurring supersede, stale-source
gate, signing) but writes its result to a staging file instead of the record. This gate
reads the staged note, and the status write lands it as its companion note, so a worker
close is two goal-record writes (status plus note, then the stamp batch) where a separate
note write made three. A note the producer declines (the record already has one) stages
nothing, and the record's note stands. A recurring goal is written directly, because its
status goes through `aspirations-complete-by.sh`, which carries no note. A close given both
`--narrative-file` and `--outcome-note-file` is refused: they name the same note. When this
gate refuses a staged note, the note is not on the record yet: fix the rows in the narrative
file and re-run the same close. The close prints that after the gate's own text, which names
the throwaway staged copy and `--outcome-note-file`.

**Exit codes.** The gate exits 3 to refuse and 0 otherwise (pass, nothing to
check, override, or a gate error it caught). do_verify refuses the close only on
3. Any other non-zero rc means the gate did not run: 1 is a Python crash or an
unimportable module, 2 an argument error. do_verify prints a WARN and closes past
it, so a broken gate cannot refuse every close (guard-5430@ayoai-mind).

**Why.** Measured on g-373-125 (a worker Body, 2026-09-23). The note said
"landed within ~5s" against a 30-second bound, but the first check ran about 115 s
after the POST. It also called a session-scratch file "owncloud push OK", and the
store could never have held that file. The own-unit verify passed both.
The per-row carrier check and the in-place fix come from a worker Body on
2026-10-08 (g-375-162): its stored note froze a NOT MET row with no carrier, and
after one refusal it read framework source 14 times, took four tries over 85
minutes to file a carrier, and 3.5 h later had still not rebuilt its
3,021-character note by hand. Its outcome 3 also deferred to a completed goal,
which passed once another row named a live one.

---

# Deferred Outcomes (g-115-11058, g-115-15631)

A goal that closes with an outcome it could not measure pushes that outcome into a later
goal, the CARRIER. The closing side is gated (the Closure Evidence Table above, g-375-05: a `NOT MET`
row must say `deferred to <live goal-id>`). `deferred_outcomes` is the carrier's side: a
registered goal field, a list, that counts what other goals pushed into it, and a completion
gate that makes the carrier answer for each entry before it closes. It adds to the carrier's
`verification.outcomes`; it never replaces them.

An entry is an object. Unknown keys are refused.

| key | required | meaning |
|---|---|---|
| `from_goal` | yes | the goal that pushed the outcome here (a goal id) |
| `outcome_index` | no | 1-based index into `from_goal`'s `verification.outcomes`; null when the deferral was not an outcome row |
| `text` | yes | the deferred verification, stated so a reader who was not there can act on it |
| `deferred_at`, `deferred_by` | yes | ISO timestamp, and the agent that wrote the entry |
| `disposition` | no | `met`, `not-met` or `re-deferred`. Absent means UNADDRESSED |
| `evidence` | with `met` / `not-met` | met: the measured value and where it came from. not-met: what is missing, and why this goal closes anyway |
| `re_deferred_to` | with `re-deferred` | the goal id that now carries it. Not this goal. Checked for form at the close, and for liveness when the disposition is written (below) |
| `addressed_at`, `addressed_by` | no | when, and by whom, the disposition was set |

**Adding an entry.** `bash core/scripts/goal-deferred-outcome-append.sh <carrier> --from-goal <goal-id>
[--outcome-index N] (--text T | --text-file F | --text-stdin)` appends exactly one entry (`--deferred-by`
and `--deferred-at` default to the caller and now). The write is `aspirations-update-goal.sh <carrier>
deferred_outcomes '{"append": <entry>}'`: the daemon composes the list while it holds the goal lock, so two
goals deferring to one carrier at the same moment both land, in either order, and an append cannot overwrite
an answer the carrier's closer is writing. A malformed entry, an entry that arrives already answered, and a
repeat of an obligation the record holds (the same `from_goal` and `outcome_index`, or the same text when
there is no index) are refused with nothing written. The script reads the carrier back from the store and
says whether it agreed. A daemon older than the form refuses the object: restart it
(`bash core/scripts/mind-api-start.sh --restart`). A completed close appends its own: one entry for each NOT
MET row that defers, on the first goal the row names that can hold it. A goal in the other queue is left to
this script, and the close says so on stderr.

**Answering entries.** The carrier's closer sets each entry's disposition with
`aspirations-update-goal.sh <carrier> deferred_outcomes '<json array>'`, which REPLACES the whole list. Read
the carrier with `aspirations-query.sh --goal-field goal_id <carrier> --full`, set the dispositions, write the
full list back, then read the carrier again. The write is checked by
`gates/deferred_outcomes.py validate_value`: a malformed entry, or a list that omits an entry the record
already holds, is refused with `deferred_outcomes_invalid`. Entries are never removed; an entry is answered
by a disposition. Across machines the store merge unions the two lists by (`from_goal`, `outcome_index`), or
(`from_goal`, `text`) with no index, an answered copy winning (g-115-16174). The closing goal's own
`deferred to` row stays the record of its side. A parked carrier shows a groomer what it owes (`owes` in the
bite, the whole entries in `groom-kit.sh show`), and a `merge` verdict appends its unanswered entries to the
survivor.

**The gate.** `status` -> `completed` on a goal holding an entry with no disposition, or a
disposition missing what it needs (the table above), is refused with
`deferred_outcomes_unaddressed`. `update_goal` calls it in both write paths: the daemon
(`mind_api/src/endpoints/aspirations_write.py`, the live one) and the CLI mirror
(`core/scripts/aspirations.py`). Both import `gates/deferred_outcomes.py`, so they cannot
disagree. Recurring goals are not checked. A goal with no `deferred_outcomes` is untouched.
There is no override flag, on purpose: the remedy is data. Set the dispositions
(`not-met` with its evidence is always available) and retry the close. A flag would be a
second remedy to plumb through `iteration-close.sh`.

**Liveness of a re-deferral.** An entry answered `re-deferred` must name a goal that can still carry it. The
write is refused with `deferred_outcomes_invalid`, the entry named, when `re_deferred_to` names no goal in the
world or agent queue, a closed one, or a parked one: the outcome was handed on once already, and nobody
picks a parked goal up. The remedy is a committed goal, or `not-met` with its evidence. `gates/deferred_outcomes.py liveness_problems` does the
check in both write paths, each handing it its own lookup, and an entry already stored with the same target
is not re-checked. A lookup that cannot run never refuses: the write proceeds and
`[deferred-outcomes-gate] <goal>: ... NOT CHECKED` is logged.

**Seeing it.** `precheck-eval.sh run-all` (aspirations-precheck, ahead of selection) lists every live goal
holding more than 3 entries with its count: `| deferred-outcome carriers: g-NNN-NN=5, ...` on the top line, and
`carriers` in the `deferred-outcomes` result. It reads the queues, not the compact (the compact carries none
of this field), says `UNREACHABLE` or `PARTIAL READ` rather than going quiet when it could not look, and
raises no flag. The verify pre-flight prints a `deferred-outcomes` line for the goal under verification: FAIL
naming each unaddressed entry with its remedy, PASS when every entry has its disposition, SKIPPED when the
goal holds none. It is `evaluate` on the stored record, read before the close and never the status write.

**Why.** Measured 2026-09-26: a pilot-run carrier (g-377-16) took 7 residual outcomes from
three closed goals as prose markers in its progress_note. Its own `verification.outcomes`
never grew, so no check at its close could see them, and no check counted them.

---

# Goal Title

One line, at most 80 characters, starting with the action (a verb) or an allowed label
(`Idea:`, `Recurring:`, `Residual:`); no ids, PR numbers, hashes, dates or paths, which
belong in the description or a field. Checked on every title write by
`core/scripts/gates/goal_title.py` (warn-first; a rule refuses once listed in
`core/config/goal-titles.yaml`). The standard, the rule ids and the rollout:
`core/config/conventions/goal-titles.md`.

---

# Origin Signal (MANDATORY)

Every goal MUST carry an `origin_signal` field citing the upstream cause that
spawned it. Enforced at write time by `core/scripts/gates/origin_signal.py`, which
the daemon runs on an added goal and on every goal of an added aspiration
(`core/scripts/origin-signal-gate.py` is the same check as a command).
Goals that reach the gate without a valid signal are rejected unless an
override (`--override-signal "<justification>"`) is supplied, which audit-logs
to `world/origin-signal-overrides.jsonl`.

## Allowed prefixes

| Prefix | Cites | Typical caller |
|--------|-------|----------------|
| `user_directive` | Direct user request | `/respond`, `/create-aspiration from-user` |
| `board_post:<id>` | Coordination-board post | `board_triage.py` (a `GOAL` disposition), directive-routing |
| `review_request:<id>` | A typed `review-request` post: the Review Gate's ask, an exempt intake head (P4) | `board_triage.py` `goal_origin`, `aspirations-all-blocked` B0 S2 |
| `pending_question:<id>` | Unanswered user question | pending-question handlers |
| `failing_test:<id>` | Failing test run | `run-test-circuit` |
| `resolved_hypothesis:<id>` | Pipeline resolution | `review-hypotheses`, signal-gated fallback |
| `low_confidence_node:<path>` | Tree node below confidence floor | retrieval-driven follow-up |
| `recurring_cadence:<id>` | Cadence-driven re-fire | `/run-processor` monitor, relocated recurrings |
| `decomposition:<parent-id>` | HTN breakdown | `/decompose` sub-goal loop |
| `parent_aspiration:<asp-id>` | Aspiration's motivation | `/create-aspiration`, complete-review |
| `unblock:<goal-id>` | CREATE_BLOCKER or unblock conversion | `create-blocker.py`, stall-goal-filer |
| `investigate:<ctx>` | Cognitive primitive — investigate | weakness analysis, execution reflection |
| `idea:<ctx>` | Cognitive primitive — idea | cargo-cult detector, scope-creep deferral |
| `maintain:<ctx>` | Cognitive primitive — maintain | self-correction framework maintenance |
| `idle_fallback` | Retired 2026-12-26: an idle agent files no goal; older goals carry it | none |

## Derivation rules

1. Cite the earliest upstream cause, not the immediate parent. "The strategic
   scan detected X → investigate" is `investigate:strategic-scan-X`, not
   `investigate:{just-completed-goal-id}`.
2. When the trigger has an ID (blocker_id, question_id, finding_id, goal_id),
   include it: `investigate:blocker-{bid}` beats `investigate:generic`.
3. For recurring goals, cite the original recurring cadence id, not the
   relocated destination: `recurring_cadence:{original.id}`, not
   `maintain:asp-001`.
4. For cognitive-primitive conversions from an executing goal, cite the
   triggering goal: `unblock:{goal.id}`, `idea:{goal.id}`,
   `investigate:{goal.id}`.
5. User-originated work (CLI directives, replies) always uses
   `user_directive` — never `investigate:user-said-X`.

## Override flag

```
aspirations-add-goal.sh <asp-id> --override-signal "<≥20-char justification>"
```
Use only when the spawn cause genuinely cannot be classified. The override is
audited; the reviewer on `world/origin-signal-overrides.jsonl` is expected to
extract a new prefix into this table if a pattern emerges.

## One post, one goal (`names_task`, g-115-12248-a)

For `board_post:<msg-id>`, `review_request:<msg-id>` and `insight_trigger:<msg-id>` the
id IS the key, under any of the three. The goal-duplication gate refuses a second goal carrying an id that
a goal in any status, in any queue, already carries (`match_strategy`
`post_id_twin`). The one escape is the optional string field `names_task` on the
new goal: a short phrase naming the task this goal adds, non-empty and not equal
(case and whitespace aside) to the title or the `names_task` of any earlier goal on
the post. It is stored on the record, so the reason a second goal was accepted can
be read later. A twin that shares a work target with the proposal is blocked by
the `origin_signal` exact-match rule regardless, and `names_task` does not lift
that. A first handler that splits one post into several tasks sets `names_task` on
every goal after the first (18 of the 473 post-origin goals in the store on
2026-10-17 had that shape). No other origin kind is affected: shared
`user_directed:`, `alert-email:`, `decomposition:` and `parent_aspiration:` keys
keep the shared-provenance treatment (g-115-6334). Registered in
`core/scripts/_goal_fields.py`, because the add endpoint refuses an unregistered
field before the duplication gate runs.

---

# Goal Source Field (g-305-01, 2026-05-13)

Optional `goal_source` field captures **who initiated this goal** in a closed
vocabulary, separate from `origin_signal` (which cites the upstream cause).
Where `origin_signal` says "spawned from board-post msg-X", `goal_source`
says "this is user-pushed work" or "this is agent-self-generated work".

The distinction matters for cycle / strategic-drift detectors: if a user
pushes 30 framework goals in a sprint, the agent shouldn't be penalized by a
"framework-vs-domain" metric that conflates user-pushed framework work with
agent-self-generated framework work. Filtering by `goal_source` separates the
two signals.

## Allowed values

Single source of truth: `VALID_GOAL_SOURCES` in `core/scripts/_goal_source.py`
(`aspirations.py` imports it; it is not defined there — this pointer named the
importer until 2026-08-26).

**Enforcement is CLI-only, and the CLI is not the live path.** The enum is
validated in `aspirations.py validate_goal`, but the daemon writer
(`mind_api/src/endpoints/aspirations_write.py`) imports only `apply_default`
and its `_validate_goal` subset omits the check — the same omission its own
comments memorialise for `intended_agent` and two sibling fields. Under
daemon-only architecture that makes the validator inert on real filings, so an
out-of-vocabulary `goal_source` LANDS silently rather than being refused. Treat
this table as the contract a writer must honour by construction, not as one the
store will enforce for you. (Measured g-306-342, 2026-08-26.)

**Not a value: `chat-originated`.** The chat-goal lane originally prescribed it
here, which is a category error — `goal_source` answers WHO INITIATED, and a
chat request is user-initiated (`user`). WHICH LANE filed it is `origin_signal`'s
job, via the sanctioned `chat-goal:` prefix in the table below.

| Value | Meaning | Typical caller |
|-------|---------|----------------|
| `user` | User asked for this goal (CLI directive, email reply, /respond directive, pending-question answer) | `/respond`, `/create-aspiration from-user`, pending-question handlers |
| `agent-self` | Agent generated this goal autonomously (cognitive primitives, decompose, in-flight observation) | `aspirations-execute`, `/decompose`, `/create-aspiration from-self`, `aspirations-all-blocked` |
| `recurring-cycle` | This is a recurring cadence re-fire | `recurring-close.sh`, `aspirations-precheck` recurring re-arming |
| `cycle-detector` | Filed by a cycle / failure-mode detector based on telemetry (failing test, low-confidence node, resolved hypothesis, drift signal) | `run-test-circuit`, `/review-hypotheses`, `cargo-cult-detector.py`, retrieval-driven follow-up |
| `forge-skill` | Filed by `/forge-skill` (skill creation + validation pipeline) | `/forge-skill` Step 5 validation goal |
| `null` | Source unknown or pre-backfill legacy | (default for absent field; backfill assigns where inferable) |

## Auto-derivation from origin_signal

When `goal_source` is absent at goal-add time, the daemon's `add_goal` and `add`
infer it from `origin_signal` prefix using the mapping in
`core/scripts/_goal_source.py::infer` (the single source of truth, imported
by the daemon's writer and by the scripts that read or backfill the field):

| `origin_signal` prefix | Inferred `goal_source` |
|------------------------|------------------------|
| `user_directive`, `user-directed:*`, `user_directed:*`, `pending_question:*`, `chat-goal:*` | `user` |
| `recurring_cadence:*`, `recurring:*` | `recurring-cycle` |
| `failing_test:*`, `resolved_hypothesis:*`, `low_confidence_node:*`, `drift_detected:*`, `monitor:*`, `alert-email:*`, `routing-mismatch:*`, `routing-either-resolve:*`, `insight_trigger:*`, `skill-discovery-audit:*`, `blocker_pattern:*`, `unit-economics-move:*`, `s3-churn:*`, `detector:*` | `cycle-detector` |
| `decomposition:*`, `parent_aspiration:*`, `unblock:*`, `investigate:*`, `investigation:*`, `idea:*`, `maintain:*`, `apply:*`, `brief:*`, `board_post:*`, `review_request:*`, `program-change-proposal:*`, `successor:*`, `idle_fallback` | `agent-self` |

**Owner-ask provenance (P7: observed from 2026-11-30, enforced from 2026-12-01).** An owner
head (the `user` row above) is the filer's own label. Both routing twins stamp
`owner_ask_provenance` = `{kind, session_mode, reason}` on every owner-labelled goal BEFORE
intake routing (`reason`, added 2026-12-01, at most 600 characters: the route that decided
and, for `none`, why each route failed, every missed cite token named with its miss from
`_owner_cite.check`). The first kind that holds wins: `question` for a `pending_question:` goal;
`interactive` when the filing session's binding mode is `assistant` or `reader` and that
binding names the filing agent (a binding read without an agent proves nothing), and since
2026-12-26 that stamp also carries `quotes_owner`, true only when the goal's title or
description quotes 24 characters in a row (40 until 2026-12-27) of a message the owner typed or
pasted there: a person at the session is not a person who asked for this goal;
`user_context` for the owner's own world filing (`gates.origin_signal.world_user_context`,
the predicate intake routing reads); `cited` when `owner_cites` proves the ask; `none`
otherwise. `core/scripts/_owner_cite.py` reads at most 5 cite tokens from 2048 characters,
and four shapes prove an ask: the id of a goal on the SAME aspiration in the SAME store
whose own stamp reads `interactive` (not with `quotes_owner: false`), `cited` or `user_context`;
`booking:<key>` for the live booked run, when its tag is on the goal's own aspiration;
`inbound:<name>` for a directive this box's drain claimed (the record's file name, percent-encoded
as the drain writes it since 2026-12-01, found in
`$INBOUND_SPOOL_ROOT/$INBOUND_ENVIRONMENT_KEY/{processing,processed}/`;
an absolute path to the record still reads; the record's `kind` is `directive`, and the
description opens with the record's text and the drain's footer); and `prompt:<id>` for a
message the owner typed into the filing session (`core/scripts/_owner_prompt.py`). In a
session bound to the filing agent, in any mode (only `autonomous` before 2026-12-26), the
UserPromptSubmit hook records each message of at least 24 characters that is no machine's text
(one that opens with `<` or `/`, unless it was pasted, or with one of
`_owner_prompt.MACHINE_OPENINGS`: a perception, an operator script's relaunch line, a worker's own
wakeups) in that session's `owner-prompts.jsonl`, drops those older than 24 h there, and in `autonomous` mode tells the session
the id; the cite holds when the record is in the filing session's own log, at
most 24 h old, the goal's title or description quotes 24 characters of it in a row, whitespace
collapsed, and the session's own transcript has those words in a message a person sent in those
24 h (since 2026-12-27: the hook also runs on what a session schedules for itself and is not told
who sent a message; Claude Code marks a person's as `"origin": {"kind": "human"}`). The quote of an
interactive filing passes the same test. A board message proves nothing and is no longer read
(removed 2026-12-01): the board takes a post's author from its caller, and a direct store write
can name any author. With the candidate tier on, intake routing parks `none` as a candidate, HIGH included, parks an
`interactive` goal that quotes nothing the owner typed unless it is HIGH, and keeps a completed
record completed (`gates/intake_route.py`; the one test of both is
`_goal_source.owner_label_unproven`). A caller-supplied stamp is dropped,
and update-goal refuses to write it. After filing, an owner head enters `origin_signal` only
from an interactive session, except that a whole-aspiration `goals` rewrite may retype an
owner head within its class (a `pending_question:` head stays one). A `goals` rewrite never
moves a candidate to an open status: a candidate leaves the tier through update-goal's
status write, which runs the P5 promote check, or through a groom verdict.

One kind is written on a goal of any head: `inherited`, when the goal holds a piece of what the
owner asked for. The add path writes it on a part (`decomposition:<goal>`) or a leftover
(`residual:<goal>`, `successor:<goal>`) of a goal that `_goal_source.owner_asked` answers yes for. A
completed close writes it on the committed goals that take its rest over (`gates/residual_work.hand_over`):
those its note names with "deferred to" or "carried by", and those that take one of its outcomes. It passes
on the same way, so the third goal in a row carries it too. Three readers act on the mark: the door files a
part or a leftover that carries it into the queue whatever its priority, the residual gate refuses a close
that leaves its rest with a parked goal (`gates/residual_work.py` says which words it reads), and
`groom-verdict.sh demote` refuses the goal. It proves no ask (`_owner_cite` does not take it). Limits: a
close marks goals of its own queue only; an entry added by hand brings the mark only when the owner's goal
closes naming that goal; a goal filed as `candidate` on purpose stays parked; and a raw status write can
still park a marked goal.

**Owner promote (P5, proven with P7's cites, 2026-12-01).** `promoted_by: owner` written from
a session the owner is not at must be proven: by the owner's interactive session, or by
`cites` naming a goal the owner filed (stamped `interactive`, `cited` or `user_context`, in
any store, archive included) whose title or description names the promoted goal's id
(`_owner_cite.names_goal`). A board post proves nothing. `promote_check` takes the proof as
`owner_proof`; a missing or raising proof refuses.

Limits: the session id and the agent are still the caller's headers, so a process that
deliberately borrows another session of the same agent is outside what this closes. Each file
a cite reads has one writer, and the agent's own tools may not write it (P7 review,
2026-12-01, `core/scripts/_owner_proof_paths.py`): path-resolution-hook refuses a Write, Edit
or MultiEdit to a goal store or an `owner-prompts.jsonl` outside a `tmp`, `temp` or `scratch`
directory, to the booking file, and to anything under `INBOUND_SPOOL_ROOT`; bash-store-write-guard
refuses a Bash write to the same files, with no override for the last three. NotebookEdit needs
no guard: it refuses any path that does not end `.ipynb` (measured 2026-12-02), and none of
these stores and records is a notebook. Neither guard stops a process that
writes outside those tools, or a Bash write whose target the guard cannot read off
the command (a path built inside a program, a `cd` followed by a bare name). Signing the
records would not close that gap on a box where the agent and the writers run as one user,
since the agent can read any key the writers can, so no signature is built. The transcript is
Claude Code's own file and no guard covers it; a row added there by hand proves nothing alone,
since the record must hold the words too. Text another seat or a program types into this
session's terminal is marked as a person's, so it can be cited as the owner's; in a session whose
transcript has no such marks, nothing typed proves an ask.
A quote proves that the owner typed those words, not that they asked for this goal:
one message can stand behind several goals, and the quote is there for a reader to judge. The
log keeps each message in plain text; 24 h limits its use, not its life. A goal filed before
the stamp existed cannot be cited.
`goal-flow-report.py` books an
unproven owner label under the unvetted `user_unproven` door (`UNVETTED_DEF` 6). Both fields are
registered in `core/scripts/_goal_fields.py`.

Variant prefixes (`investigation:` vs canonical `investigate:`, `user-directed:`
vs canonical `user_directive`, etc.) are recognized for backward compatibility
with production records pre-dating this field. New goals should use the
canonical prefixes from the Origin Signal table above.

Explicit `goal_source` in the goal record always wins; auto-derive only fills
absent values. Forge-skill goals must set `goal_source: forge-skill` explicitly
(no signal-prefix maps to it).

## Consumers

- A future cycle-detector consumer (not yet implemented; would live at
  `core/scripts/cycle-detector.py`) should filter to
  `goal_source in {agent-self, cycle-detector}` before computing drift ratios,
  so a user-pushed framework sprint doesn't inflate the "framework dominates"
  signal. Until that script exists, this filter is the responsibility of any
  consumer that calculates drift ratios from `goal_source`.
- `agent-completion-report` — surface "of N goals this window, X were user-
  initiated, Y agent-self, Z recurring" so the user can see the work-source
  split, and the agent isn't perceived as dragging when it's executing user
  instructions.

## Set via

- Goal creators pass `"goal_source": "user"` (or any valid enum value) in the
  JSON to `aspirations-add-goal.sh` / `aspirations-add.sh`. Omit to let auto-
  derive fill it.
- Backfill on existing goals: `py -3 core/scripts/backfill-goal-source.py
  --apply` (dry-run by default).
- Manual update: `aspirations-update-goal.sh <goal-id> goal_source <value>`.

## Backward compatibility

Field is optional and defaults to `null` for goals predating this change. The
backfill script populates `null` entries where the origin_signal prefix maps
cleanly; entries that cannot be classified remain `null` and contribute zero
to drift-detector denominators (excluded, not penalized).

---

# Owner Approval Field (`owner_approval`, g-378-18048)

```json
{
  "id": "g-115-123",
  "owner_approval": {
    "ref": "msg-20261210-182123-agent-693",
    "quote": "yes, go ahead and run the update",
    "approved_at": "2026-12-10T18:21:23"
  }
}
```

`owner_approval` says the owner approved THIS goal by name, in their own words, so the
strategic-focus floor may treat it as focus work although it sits outside the directive's
lanes. It is optional and no marker means no statement: a goal without one is ranked exactly
as before.

## Why it exists

`apply_strategic_focus_floor` (`goal-selector.py`) keeps one directive-lane goal at index 0
whenever the scorer's top eligible pick is not lane work, and the lanes are the `asp-NNN` ids
in the owner's directive text. A goal the owner approved by name that sits outside those lanes
could not be selected while any lane goal was claimable. The only way to run it was to append
its aspiration to the owner's own directive and take the note out again afterwards, which edits
the owner's words. The marker records the approval on the goal and leaves the directive alone.

## Shape

Exactly `ref`, `quote`, `approved_at` and an optional `cite`; any other key is refused.
`ref` is the id of a record on the `decisions` board channel (`msg-...`). `quote` is the
owner's own words, 12 to 600 characters once whitespace collapses; it is compared with the
record's text case-folded and whitespace-collapsed. `approved_at` is `YYYY-MM-DDTHH:MM:SS`,
UTC. `cite` is `prompt:<id>`, see "Who may write it". `core/scripts/_owner_approval.py` is the
one definition of the shape, the lapse and the record check; the writers and the selector both
call it. The field is registered in `core/scripts/_goal_fields.py` as known and as structured,
so JSON text that does not parse is refused at write time.

## What the selector honors

A marker is honored only when all of these hold: the shape is whole; `approved_at` is at most
`owner_approval.ttl_days` old (`core/config/aspirations.yaml`, default 14) and no more than
1 h ahead of the reader's clock; and `ref` resolves on this box to a `decisions` record whose
text contains `quote`. Otherwise the selector ignores it, prints one `WARN` line naming the
reason, and the goal competes as it did before. A marker only ever adds a goal to the floor's
nominees; it never excludes one.

An honored goal is a nominee, ranked with the lane rows by `lane_nominee_rank` (priority, then
score). Every exclusion of the floor still applies to it: recurring goals, `Resolve hypothesis:`
goals, owner-`PARKED` goals, goals routed to another agent, and a reducer-only goal for a worker
Body. The drain-lane and deadline yields still come first, and a lane goal the scorer already
holds at the top is honored as before. When the scorer's own top eligible pick is an honored
goal, the floor stands down and the later floors read that as a prior hoist. With no honored
marker in the pool the floor returns what it returned before, because the status keys below are
sparse: `owner_approved` (the honored goal ids), `owner_approval_ignored` (`{goal_id: reason}`),
`yielded_to_owner_approval` with `owner_approval_goal` and `owner_approval_ref`, and
`picked_by_owner_approval` with `owner_approval_ref`. The floor banner names the ref, and the
inert-lane banner says the floor can still promote an approved goal.

## Who may write it

A board record is no proof of who spoke (P7 review, 2026-12-01: the board takes a post's author
from its caller), so `ref` is an auditable pointer and the trust anchor is the write path:

- update-goal from an interactive session (binding mode `assistant` or `reader`, bound to the
  writing agent): a chat body recording the owner's words after the owner said them;
- update-goal from any session with `cite: "prompt:<id>"`, naming a message the owner typed
  into THAT session (`owner-prompts.jsonl`, at most 24 h old, containing the quote, and sent by a
  person as for `owner_cites`);
- a clear (`null`, `""` or `{}`) from any session, since it only takes an approval away.

The loop never approves a goal on its own. add-goal drops a marker its caller supplies, and a
whole-aspiration `goals` rewrite keeps the stored value and drops a new one. Both update-goal
twins (the daemon and the CLI) call `_goal_source.owner_field_refusal` with the writing
session's directory. The session id and the agent are still the caller's headers, the same limit
the P7 stamp has. To set it, post the owner's words on the `decisions` channel first
(`board-post.sh --channel decisions --type decision`, body on stdin), then
`aspirations-update-goal.sh <goal-id> owner_approval '<json>'` with the id of the record posted.

## Not covered

No scoring weight changes, and lane parsing and the other floors are untouched. A lapsed marker
is renewed by writing a new one with the owner's current words. A record posted on another box
that has not synced yet reads as unresolved, so the marker is ignored with a warning until it
arrives.

---

# Filed-By Agent Field (g-318-01, 2026-06-13)

Optional `filed_by_agent` field records **which agent filed (added) this goal**,
stamped at add time from the requesting agent (the `X-Mind-Agent` header).
Distinct from `goal_source` (the *initiation class* — user vs agent-self vs
recurring) and from `completed_by` / `claimed_by` (which name the agent that
*executed* the goal). `filed_by_agent` answers a question none of the others
can: **"who filed the goal that later expired?"** — the churn signal for the
per-agent contribution-vs-harm scorecard (asp-318 / g-318-02). Previously this
could only be inferred by heuristics (which queue the goal lives in, or
git-blame on the add).

## Stamped at

The sole live goal-add path: the daemon endpoint
`mind_api/src/endpoints/aspirations_write.py` `add_goal` handler (what
`aspirations-add-goal.sh` POSTs to). The pre-2026-05-14 Python CLI
`cmd_add_goal` no longer exists (daemon-only migration). The stamp uses
`goal.setdefault("filed_by_agent", agent)` — so an explicit caller-supplied
value (a goal filed on behalf of another agent) is preserved, and an empty
agent resolution leaves the field unset (read-time `unknown`) rather than blank.

## Validation

`aspirations.py::validate_goal` accepts null or string and rejects non-string.
It is NOT constrained to the active-agent roster — a goal filed by an agent
later removed from the team still validates (same policy as `abstained_by`).

## Backward compatibility

Field is optional; goals predating this change have no `filed_by_agent` and read
as `unknown`. No requirement clause (absence never raises). Like `claimed_by`,
the field is intentionally NOT in `COMPACT_GOAL_KEEP` — attribution fields are
dropped from compact goals.

---

# Reopen Stamp Field (`reopened_at`, g-115-15270, 2026-11-19)

`reopened_at` records when a goal that is not recurring was last moved OUT of a
terminal status: a deliberate reopen. It exists for the goal merge. The merge
lets a status in its own terminal set dominate a non-terminal one, so that a
copy which never saw a close cannot revert it (the 2026-07-03 clobber). On its
own that rule cannot tell such a copy from a reopen made AFTER the close, and it
put the terminal status back over three measured reopens (g-115-15270). The
writers and the merge use different terminal sets; each is listed below.

## Stamped at

Both per-field status writers, in the same write as the status change:
`core/scripts/aspirations.py` `cmd_update_goal` and its daemon twin
`mind_api/src/endpoints/aspirations_write.py` `update_goal` (byte-parallel,
guard-742@ayoai-mind). The stamp is set when the stored status is in the writer's terminal
set (`completed`, `skipped`, `expired`, `decomposed`, `superseded`), the new
status is not, and the goal is not recurring. Its value is that write's
`last_modified`, or one second past the stored stamp when the stored stamp is
not older, so a writer that has seen a stamp always writes a strictly newer
one. Nothing clears it: a later re-close keeps the stamp and stays in the same
epoch. The definition (`FIELD`, `read`, `next_stamp`) lives in
`core/scripts/_reopen_stamp.py`, shared by both writers and the merge.

Never write it by hand through update-goal. A stamp says what its copy saw, and
a hand-written one makes that copy decide the merged status.

## Read by

`core/scripts/coordination_merge.py` `_merge_goal`, on every merge route.

- **Field:** the newer well-formed stamp wins. A malformed value (not
  `YYYY-MM-DDTHH:MM:SS`, or not a real date) reads as absent, so it can never
  outrank a real stamp.
- **Status, goals that are not recurring:** when the two copies carry different
  stamps, the copy with the newer stamp decides the status. When the stamps are
  equal, or both absent, a status in the merge's own terminal set (`completed`,
  `skipped`, `expired`) dominates as before; `decomposed` and `superseded` do
  not.
- **Policy:** a close made on a copy that never saw a reopen loses to that
  reopen, whatever the clocks say. Only the stamp records what a copy saw;
  `last_modified` and `completed_at` do not.
- **Not changed:** the merge's own terminal set (three statuses), the claim
  rule, the completion stamps and the base pick. A recurring goal is never
  stamped, and its merged status ignores any stamp.

## Validation

No `validate_goal` clause. The merge treats a malformed value as absent, so a
damaged stamp takes its copy out of the comparison instead of failing a write.

## Backward compatibility and rollout

Optional and going-forward: a goal reopened before this change carries no
stamp, and two copies without one merge exactly as before. Registered in
`_goal_fields.GOAL_KNOWN_FIELDS`. Not in `_COMPACT_GOAL_KEEP` or the summary
projection, because no compact reader decides on it.

The rollout was read complete on 2026-11-19: from 20:46:04Z every box measured
ran the change (g-115-15270). A box that rejoins on older code, or an old
daemon that starts again, brings back the first case below, and counts the
field as an undeclared name in `goal-field-census-ratchet` until it takes the
change.

## Not covered

Keep the 25-minute re-read after a reopen (guard-5765@ayoai-mind) for these cases; the
stamp does not decide them (g-115-15270):

- **Old code:** a merge on a box that has not taken the change copies a newer
  stamp along with the old status, and the result then reads as a re-close in
  the same epoch.
- **Old reopens:** a reopen made before the change carries no stamp.
- **The shape-recurring recovery**, which repairs a goal whose recurring flag
  was lost (`find_shape_recurring_corrupted` in `aspirations.py`,
  `_find_shape_recurring_corrupted` in its daemon twin), reopens it without a
  stamp.
- **The base pick:** a stale closed copy that wins the base pick brings its
  close fields back beside the reopened status, and can clear a claim held on
  the reopened copy.
- **Fold order:** when three or more copies merge, the order of folding can
  still choose between `pending` and `in-progress`, never between an open and a
  closed status.
- **The stranded-claim sweep**, CORRECTED IN PART by g-115-15398 (2026-11-20).
  This line read "writes `pending` without an expected status, so it can
  reopen a goal that closed between its read and its write, and the stamp then
  makes that reopen hold". Now the claimed path makes no status write (the
  release alone returns an in-progress goal to pending), and the no-claim flip
  sends the status its scan read as a field precondition. Still not covered: a
  box whose checkout has not taken the change runs the old sweep, and where
  that box's daemon stamps reopens the reopen still holds; a daemon older than
  the field precondition (g-115-10535) ignores it, so the flip stands, marked
  `precondition_unconfirmed`; and a status that leaves the value the scan read
  and returns to it before the write passes the precondition.

---

# Per-Field Amendment Stamps (`amended_fields`, g-115-15406, 2026-11-24)

`amended_fields` maps a goal field name to the time a writer last changed that field.
It exists for the goal merge, and for writers that change one field and leave
`last_modified` alone: the stale-blocker cascade, which drops a finished goal from its
dependents' `blocked_by`, is the measured one (g-384-27: removed at 16:12:06Z, put back
by a merge 161.5 s later). The merge picks a whole-record base by `last_modified` and, on
a tie, by the canonical JSON of the record, so such an amendment survived only when its
copy happened to be picked. The name and shape are those of the per-field stamps on
guardrail, reasoning-bank and tree-node entries (`coordination_merge._merge_stamp_map`
serves them all); on a goal the map holds exactly the two fields below.

## Fields that carry a stamp

`blocked_by` and `blocked_since` (`_goal_field_stamp.STAMPED_FIELDS`). Every other goal
field is left to the base pick. A field joins that tuple only in the same change that
makes EVERY writer of it stamp: an unstamped later write loses to an earlier stamped one
(rb-5493@ayoai-mind, guard-2872@ayoai-mind).

## Stamped at

Every writer of a stamped field, in the same locked write as the field. Each takes
`snapshot(goal)` before it mutates the goal and `stamp_changes(goal, before, now)` after
its last mutation of that goal:

- `core/scripts/aspirations.py` `cmd_update_goal` and its daemon twin
  `mind_api/src/endpoints/aspirations_write.py` `update_goal` (byte-parallel,
  guard-742@ayoai-mind): a direct write of `blocked_by`; the `blocked_since` that write
  sets beside it (set when unset, never overwritten, nulled when `blocked_by` is emptied);
  and `status` `blocked` starting `blocked_since`. `now` is the write's own `last_modified`.
- The stale-blocker cascades, `aspirations.py` `_clear_stale_blockers` and
  `aspirations_write.py` `_clear_stale_blockers_inline`, which run on every terminal
  status and drop the finished goal from each dependent's `blocked_by`. `now` is one
  `datetime.now().isoformat(timespec="seconds")` per call. They do NOT move the
  dependent's `last_modified`: the claim rule reads a null-claim side whose
  `last_modified` postdates `claimed_at` as a release (g-115-2547), and a bump by a
  cascade would present exactly that (inferred from that rule, not reproduced).
- `core/scripts/_decomposed_dependents.py` `apply`, which re-points a decomposed
  parent's dependents at its sinks. Both doors call it with the decomposing write's
  `last_modified` as `now`, so the module reads no clock.
- `dependent-unblock.py` and `delivery-recheck.py` write through
  `aspirations-update-goal.sh`, so they ride the door above.

The rules of a stamp live in `core/scripts/_goal_field_stamp.py` (stdlib only, no clock,
one definition shared by both doors, the re-pointer and the merge):

- Only a field whose value CHANGED is stamped. An absent key reads as None and `[]`
  against None is a change. A write that leaves the value as it was must not outrank a
  peer's real change, and a goal none of the fields changed on is left byte-identical.
- A stamp is strictly newer than the stamp the copy already holds for that field: `now`,
  or one second past the held stamp when that is not older.
- `now` is the write's own moment in the `last_modified` shape (`YYYY-MM-DDTHH:MM:SS`);
  a writer that cannot name it raises before the goal is touched.
- Nothing clears a stamp. The map is written with sorted keys.

Never write `amended_fields` by hand through update-goal: a stamp says what its copy
saw, and a hand-written one makes that copy decide the field.

## Left to the base pick

By design, each with its reason (the `LEFT_TO_THE_BASE_PICK` table in the writer test):

- **Creation:** `aspirations_write.py` `_add_goal_once` and the aspiration `add` route set
  `blocked_since` on a goal no peer holds yet, so no peer copy carries a stamp to lose to.
  `aspirations-file-goalset.py` `build_body` is that route's client: it rewrites a plan's
  `blocked_by` to the ids the route assigned, in the body of a goal not yet created.
- **The terminal normalizers:** `aspirations.py` `_normalize_terminal_goal`, and
  `aspirations_write.py` `_normalize_terminal_goals_in` and
  `_normalize_terminal_goals_cli_parity`, null a field on a goal that is already
  terminal. No reader consumes it there and the next write renormalizes.
- **`update-goal-fields`** cannot reach a stamped field: its allowlist
  (`_BATCH_ALLOWED_FIELDS`) names neither.
- **Not writers of a goal:** `dependency-cycle-check.py` `_build_edge_kinds` and `main` use
  the two field names as edge labels and report keys in a detective-only cycle report.
- **Every other goal field**, nested ones included. `verification.preconditions` would
  need a stamp per entry.

`core/scripts/tests/test_goal_field_stamp_writers.py` scans every production source under
`core/scripts` and `mind_api/src` (954 files on 2026-11-24; 13 functions write a stamped
field: the five that stamp, the five left above and the three named in the two bullets
above) and fails the day a function writes a stamped field without stamping: add the
snapshot and `stamp_changes`, or name the function in `LEFT_TO_THE_BASE_PICK` with the
reason.
`test_goal_field_amendment_survives_merge.py` pins the merge half.

## Read by

`core/scripts/coordination_merge.py` `_merge_goal`, on every merge route (the own-cloud
merge and the version-control merge driver for the ledger files).

- **Maps:** unioned per key, the later well-formed stamp for each. A malformed value
  reads as absent, so it can never outrank a real stamp.
- **Fields:** for each stamped field, when the two copies carry different stamps, the
  copy with the strictly later stamp decides the field, ABSENCE INCLUDED (a popped key
  is a deletion that the one-sided-key rule would otherwise undo). Equal stamps, or
  none, leave the base pick, so a record no writer has stamped merges exactly as before.
- **Status:** when the stamped copy EMPTIED a non-empty `blocked_by`, a merged `blocked`
  status without a `blocker_ref` returns to `pending`, as the writers do (g-115-6262).
  The merge never bumps `last_modified` to get this.
- **Not changed:** the base pick, the claim rule, the monotonic fields and the reopen
  stamp.

## Validation

No `validate_goal` clause. The merge treats a malformed value as absent, so a damaged
stamp takes its copy out of the comparison instead of failing a write.

## Backward compatibility and rollout

Optional and going-forward: a goal amended before this change carries no stamp, and two
copies without one merge exactly as before. Registered in `_goal_fields.GOAL_KNOWN_FIELDS`.
Not in `_COMPACT_GOAL_KEEP`, because the compact readers decide on `blocked_by` and
`blocked_since`, never on their stamps. A framework copy that takes `coordination_merge.py`
must take `_goal_field_stamp.py` with it: the merge imports it at module level.

## Not covered

- **Old code:** a box that has not taken the change runs the old merge, which still lets
  the content tiebreak put an amended `blocked_by` back, and counts the name as an
  undeclared goal field in `goal-field-census-ratchet`.
- **Old code writing:** such a box writes `blocked_by` with no stamp, and an unstamped
  later write loses to an earlier stamped one when it merges with a stamped copy.
- **Amendments made before the change** carry no stamp and ride the base pick.
- **Shape 5 for the other fields:** an older copy that carries a later `last_modified`
  still wins every field that is not stamped.

---

# Recurring Goal Fields

Goals that re-fire on a schedule use these fields:

- `recurring`: `true`/`false` — whether the goal repeats. Set to `false` to permanently stop.
- `interval_hours`: positive number — hours between executions (e.g., 0.25, 4, 8, 24). Default: 24.
- `offload_decision`: string — **REQUIRED at add time when `recurring: true` or `interval_hours` is present** (operator-offload gate, gh-005 in `meta/aspiration-generation-strategy.yaml`). One line stating why this work stays on the LLM loop instead of becoming an Ayoai-Operator scheduled job: `"stays-mind: judgement/retrieval-heavy (<what>)"`, `"stays-mind: mind-box-local state (<what>); not timer: <why>"`, `"stays-mind: web research"`, `"operator-pull: reads <JobName> audit rows"`, or `"timer: <monitor-id>"`. The third home (g-390-12) is the wall-clock detection-monitor timer: the id must be listed in `world/conventions/detection-monitors.yaml` (an unknown id is refused; an unreadable registry passes and the gate says it did not check). Box-local state rules out the operator, not the timer, so a box-local reason that gives no other ground (judgement, retrieval, research) is refused without its `not timer:` clause. Enforced at both daemon add sites in `mind_api/src/endpoints/aspirations_write.py`; bypass with `--override-offload "<reason>"`. Rationale: a recurring goal burns a full LLM iteration every cycle — deterministic + clocked + checkable work belongs on the operator (`/build-operator-job`, `world/conventions/operator-ramp.md`, rb-3281@ayoai-mind). Goals predating 2026-07-13 have no field (gate fires only on ADD, never retroactively).
- `remind_days`: DEPRECATED — converted to `interval_hours * 24` for backward compatibility. Use `interval_hours` for new goals.
- `lastAchievedAt`: `YYYY-MM-DDTHH:MM:SS` — full ISO 8601 timestamp of last completion. Legacy `YYYY-MM-DD` format is accepted (assumes start of day).
- `achievedCount`: integer — total times completed
- `currentStreak`: integer — consecutive on-time completions. Resets to 1 when `hours_since(lastAchievedAt) > streak_mult * interval_hours` at completion time (missed interval; `streak_mult` is `recurring.streak_mult` in `core/config/aspirations.yaml`). First completion always starts at 1.
- `longestStreak`: integer — best streak ever
- `windowStreak`: integer (default 0, schema-additive) — tolerant streak counting cycles within `windowStreakMultiplier × interval_hours`. Distinct from `currentStreak`: tolerates wider gaps for "fire at least once per N intervals" semantics. Origin: LifingPolls plan item 6 (2026-05-08).
- `longestWindowStreak`: integer (default 0) — best window streak ever.
- `windowStreakMultiplier`: integer (default 7) — how many intervals can elapse before window streak resets. 7 is suitable for daily-ish goals expected to fire at least weekly; raise for quarterly cadences, lower for stricter.
- `consecutive_routine`: integer (default 0, schema-additive) — cross-session count of consecutive `outcome=routine` closes via `recurring-close.sh`. Increments on routine, resets on deep, resets to 0 again after `cargo-cult-detector.py` files an Idea. Distinct from `loop_state.routine_streaks[goal_id]` which is per-session anti-drift; this counter survives session boundaries so a recurring goal that returns nothing actionable across multiple sessions is detectable.
- `consecutive_deep`: integer (default 0, schema-additive) — mirror counter to `consecutive_routine`. Increments on `outcome=deep` closes, resets on routine. Drives auto-contract: when `consecutive_deep >= recurring.deep_streak_contract_threshold` (default 3), `cargo-cult-detector.py --contract-mode` divides `interval_hours` by `recurring.deep_streak_contract_divisor` (default 1.5) — capped at `recurring.contract_floor_ratio × original_interval_hours` (default 0.33). Past the floor, or when the goal really fires far less often than its interval says, the interval stays, the counter goes back to 0 and nothing is filed. Origin: LifingPolls plan item 4 (2026-05-08).

---

# Cross-Aspiration Support (Item 2 — LifingPolls 2026-05-08)

Goals can declare that completing them advances OTHER aspirations in addition
to their own parent. Soft attribution only — completion still ticks the
parent aspiration; this is a scoring-time bonus, not a structural change.

```yaml
supports: ["asp-181", "asp-274"]   # additive, optional
```

`goal-selector.py` criterion `cross_aspiration_support` reads each entry,
looks up the supported aspiration's completion ratio, and adds
`(ratio² × 2.5) × 0.3` per support — capped at +2.0 total. Goals
supporting near-complete aspirations score higher (consolidation pull
extends across aspiration boundaries). Empty/missing field contributes 0.

Weight: `meta/goal-selection-strategy.yaml → cross_aspiration_support`
(default 0.5). Set via `aspirations-update-goal.sh <goal-id> supports
'["asp-id-1","asp-id-2"]'`.
- `fire_when`: optional structured precondition — sugar for "fire only when this upstream signal is present." Same predicate registry as `verification.preconditions` (see `preconditions.md` for predicate types). When present and evaluates `false`, the recurring goal is filtered out by `goal-selector.py` AND `recurring-precondition-sweep.py` advances `lastAchievedAt` to suppress overdue-ratio runaway. Use this for recurring probes whose target may not exist (e.g., a deploy-status probe only fires when a service is actually deployed; an archival probe only fires when stale > threshold). Distinct from `verification.preconditions` semantically — preconditions block execution; `fire_when` declares "this recurring schedule is contingent on an external signal." Mechanically they go through the same evaluator. Schema example:
  ```yaml
  fire_when:
    type: command_succeeds
    command: "bash world/scripts/probe-<deployment-resource>.sh"
  ```
- `deliverable_file`: optional string (schema-additive, g-115-2036) — path to the file a recurring goal is expected to REGENERATE on every cycle (e.g. a completion report, a metrics snapshot). When set, `recurring-close.sh` runs `deliverable-verify.py` BEFORE the verify phase bumps `lastAchievedAt`, comparing the file's mtime against the CURRENT (prior-close) `lastAchievedAt`. If the file was NOT modified since the prior close, the close emits a non-blocking `⚠ DELIVERABLE NOT REGENERATED` warning to stderr — catching the rb-428@ayoai-mind LLM-abbreviation drift where a close advances `lastAchievedAt` without the skill's deliverable-writing step having run (canonical g-001-04: 2026-07-11 close bumped `lastAchievedAt`, no write touched the report). FLAG-ONLY + fail-open: it never blocks a close (a false-stale mtime, e.g. an own-cloud stale pull, must not gate real work) and goals WITHOUT the field close exactly as before. The literal `{agent}` placeholder expands to the running agent, so a SHARED recurring goal (run by several agents under an `MIND_AGENT` override) can name a per-agent deliverable — e.g. `"agents/{agent}/COMPLETION-REPORT.md"` for the `/agent-completion-report` goal (rb-1556@ayoai-mind). Relative paths anchor to `PROJECT_ROOT`.

To permanently stop a recurring goal: set `recurring: false` via `aspirations-update-goal.sh <goal-id> recurring false`. The data layer (`cmd_update_goal` in `aspirations.py`) cascading-clears `interval_hours` and `lastAchievedAt` in the same write — preserving `achievedCount` / `currentStreak` / `longestStreak` as historical record. Without the cascade, the orphan timing fields would mislead the goal-selector's "not yet due" filter and require the archive sweep to silently repair.

To complete one cycle of a recurring goal atomically: `bash core/scripts/recurring-close.sh <goal-id> <routine|deep> --source <world|agent>` (`--source` is REQUIRED: omitting it exits 2 with a usage line). Wraps the 4 iteration-close phases, bumps `lastAchievedAt` via `aspirations-complete-by.sh` (routed inside `iteration-close.sh do_verify` when the goal is recurring), updates `consecutive_routine`, and fires the cargo-cult detector at threshold (`recurring.cargo_cult_threshold`, default 3 in `core/config/aspirations.yaml`).

Phase 0 Recurring Goal Checks resets completed recurring goals to `pending` after `interval_hours` elapses. Phase 7 skips "aspiration fully complete" for aspirations where ALL goals are recurring (perpetual aspirations).

---

# Cross-Agent Handoff Fields (Item 3, added 2026-04-18)

Optional fields that tag a goal as routed to a specific agent. Used when one
agent (e.g., a planner) identifies work for another (e.g., an implementer).
Goal-selector applies scoring bonus for the matched agent and penalty for
others; precheck escalates aged handoffs.

```yaml
handoff_to: <agent-name>      # Scoring bonus when current MIND_AGENT matches.
                              # Goals routed to other agents get -0.20 penalty.
                              # Target must be reachable via participants —
                              # [agent], [agent, user], or explicit [<name>]
                              # all qualify.
handoff_from: <agent-name>    # Spec author; the endpoints stamp both from
handoff_created_at: <ISO>     # handoff_to. A re-route resets only this one.
```

When any handoff field is set, the precheck aging check kicks in:
- At `handoff_aging.warn_hours` (default 48h): goal-selector adds escalating bonus.
- At `handoff_aging.escalate_hours` (default 72h): precheck Phase 0.5b.2 posts
  board message tagged `handoff-aged` and notifies the target agent on next boot.

Parameters: `core/config/aspirations.yaml` → `scoring.handoff_bonus` (default 0.30),
`handoff_aging.warn_hours` / `escalate_hours`.

Scoring: goal-selector.py criterion 13c. Schema is additive — goals without
`handoff_to` are unchanged.

`handoff_to` is the *routing preference*; `participants` is the
*visibility gate*.

Without these fields, the goal lands in the shared world queue with baseline
priority and may rot. With them, the target agent's boot surfaces it
(`▸ N pending handoff(s) for you`) and the selector's handoff_bonus scoring
(default +0.30) prioritizes it above unrelated work.

---

# Episode Chaining Fields (MR-Search)

Goals that undergo multi-episode chaining (retry with inter-episode reflection) accumulate an `episode_history` tracking each attempt. Populated by the Episode Chain Protocol in Phase 4 of aspirations-execute. See `core/config/aspirations.yaml` `episode_chaining` for config.

```yaml
episode_history:               # Accumulated attempts (populated by Episode Chain Protocol)
  - episode: 1
    approach: "Web research on topic X using broad search terms"
    outcome: "failed"
    key_observations: ["Search results too generic", "Domain terminology unknown"]
    reflection: "Need domain-specific terminology — check tree nodes first"
    timestamp: "2026-03-25T14:30:00"
  - episode: 2
    approach: "Targeted search using domain terms from tree node"
    outcome: "completed"
    key_observations: ["Found 3 relevant sources", "Key insight encoded"]
    reflection: null           # null on final/successful episode
    timestamp: "2026-03-25T14:45:00"
```

The episode chain captures the *progression of understanding* — how the agent's approach evolved across attempts. Step 8 tree encoding uses the full chain when present.

---

# Knowledge-Debt Closure Field

Goals that resolve an outstanding `knowledge_debt` entry in working memory declare it via `closes_knowledge_debt`. A routine-eligible goal with this field set turns deep once the debt clears or its node is touched today (`outcome-class.sh`, aspirations-execute Phase 4-post) — closing a debt produces a knowledge event that must go through the deep pipeline including immediate tree encoding.

```yaml
closes_knowledge_debt:                # Optional; default []
  - "service-response-patterns"       # node_key from working-memory knowledge_debt[]
  - "guardrail-utilization-counters"
```

- `closes_knowledge_debt`: list of `node_key` strings that appear (or appeared, before this goal ran) in working-memory `knowledge_debt`. Empty or absent = no debt closure.

Population:
- **By decompose** during goal field assembly: when a proposed goal's description/category references a `knowledge_debt[].node_key`, the field is pre-populated.
- **By aspirations-state-update Step 8** as a fallback: after tree encoding, if the updated node matches a `knowledge_debt[].node_key`, the field is back-populated via `aspirations-update-goal.sh`.

Classifier effect: `outcome-class.sh` checks this field after a routine verdict. If non-empty AND a debt entry is gone from working memory or marked resolved (or the tree node's `last_updated` is today), or either cannot be read, it returns `deep`.

---

# Execution Mode Field (MR-Search Exploration Masking)

Goals can be designated as "exploration" to shield them from negative evaluation pressure while retaining all learned information. Populated by Phase 2.5 auto-designation or set manually during goal creation. See `core/config/aspirations.yaml` `exploration_mode` for config.

- `execution_mode`: `"standard"` (default) or `"exploration"`
  - `standard`: Normal evaluation — outcomes count toward accuracy stats, streaks, evolution triggers
  - `exploration`: Shielded — outcome does NOT count toward accuracy stats, streak resets, or negative evolution triggers. But ALL information IS retained in experience archive and knowledge tree.

Auto-designation: Phase 2.5 designates goals as `exploration` when the goal's category capability_level is below `exploration_mode.auto_designate_below_capability` and the session exploration fraction is below `max_exploration_fraction`.

---

# Deferred Goal Fields

Goals that should not execute until a specific future time use these fields:

- `deferred_until`: `YYYY-MM-DDTHH:MM:SS` or `null` — ISO 8601 timestamp. Goal is filtered out of COLLECT if `now < deferred_until`. One-shot: not reset after execution. **Precedence once the time passes (g-115-3150, `goal-selector.py` defer arm):** a PAST `deferred_until` releases the goal ONLY when no `defer_reason` is set. If a `defer_reason` is also set, the goal stays suppressed while that reason is inside `defer_reason_timeout_hours` (default 120h) of `defer_reason_set_at`, and a `human_blocked:` or handoff-gated reason never expires; only a FUTURE `deferred_until` is handed to the time gate. So a goal carrying both fields is released at the later of the two, not at `deferred_until`. A grooming promote of a candidate whose date is still ahead is refused (`groom.py` exit 8, `--override-deferred`): the goal would be pending and uncollectable (g-353-13519).
- `defer_reason`: string or `null` — why this goal is deferred. **Functional filter**: a non-null `defer_reason` prevents the goal from appearing as a candidate in `goal-selector.sh`, regardless of `deferred_until`. Must be explicitly cleared (set to `null`) to re-enable the goal. Cleared automatically by aspiration grooming (check 1e) when the reason is no longer backed by an active decision. **A hold in words ends by itself (g-353-13847, `gates/net_backoff.py` `words_wait_ends_at`):** nothing re-reads a sentence, so a `precondition_unmet: ...` reason stops hiding its goal, a recurring one too, 24, 48 or 96 h (the net-backoff ladder, by the not-due hand-backs since the last progress entry) after `defer_reason_set_at` or the newest not-due release, whichever is later. A later moment the words name (`net`, `by`, `until` or `not before` + a date or a date and time, the same day too) replaces the ladder, but never inside the backoff that the hand-backs before this one had earned. The 120 h timeout stays the cap. The claim that follows says that nobody has recorded the event, unless the goal also carries a stored wait that looks for one.

**Auto-pairing**: when `defer_reason` is set with prose containing a date phrase ("Not before 2026-07-14", "after July 14, 2026", "in 7 days", "tomorrow", etc.) AND `deferred_until` is null, `cmd_update_goal` runs `defer-date-extractor.py` and auto-sets the structured time gate from the earliest future date in the prose. A caller-supplied `deferred_until` that is still in the future wins (extractor skipped). A `deferred_until` that has already LAPSED does not: the write re-derives it from the new prose (a future date there replaces it) or clears it when the prose carries none, so a carefully re-derived `defer_reason` no longer reads as drift (g-115-5131, `gates/defer_date.py` `regate`, shared by `cmd_update_goal` and the daemon's update-goal). Audit trail at `world/defer-date-extractions.jsonl`. Origin: LifingPolls plan item 5 (2026-05-08).

To defer a goal with a time gate that releases when the time passes: set `deferred_until` ALONE: `aspirations-update-goal.sh <goal-id> deferred_until "2026-03-13T20:00:00"`. Adding a `defer_reason` records why but delays the release to the later of the time and the reason's `defer_reason_timeout_hours` expiry (see Precedence above); clear it (`defer_reason null`) at the time if the goal must release exactly then. `defer-date-extractor.py` reads `YYYY-MM-DD` and `YYYY-MM-DDTHH:MM[:SS][Z]` and keeps the time of day.
To defer indefinitely (until condition resolves): `aspirations-update-goal.sh <goal-id> defer_reason "Dependency not available"` (no `deferred_until` needed).
To un-defer: `aspirations-update-goal.sh <goal-id> defer_reason null`. A clear also ends a fleet-wide not-due hold on the goal (g-391-49): a Body's `--reason-kind not-due` release holds a non-recurring goal, or a recurring goal while a live `pull_signal` bypasses its schedule (g-353-13714), out of every box's walk for 12 h (`reducer_selection_policy.latest_not_due_release_at`), or until the moment its `deferred_until` or its hold in words names, and when that hold still stands at the clear, the write sets `deferred_until` to its own moment, so the goal is offered at once, and prints one line naming the release it discharged (the daemon returns it in `warnings[]`; the wrapper prints it to stderr). A goal with no such hold keeps every field it had. A `deferred_until null` write gets the same discharge when the goal carries no `defer_reason` and the date it clears was what ended such a hold (g-378-18689): left null, the 12 h hold would come back, so the write sets `deferred_until` to its own moment and prints one line naming the release and the old date. Otherwise it writes null: a hold the old date had not ended stays in force, and a goal still carrying a `defer_reason` is discharged by that field's own clear. Shared by the daemon's update-goal and `cmd_update_goal`, and pinned by `test_defer_clear_discharges_not_due_hold.py`.

Compatible with all goal types including recurring. A recurring goal with `deferred_until` delays only its first execution; subsequent cycles use `interval_hours` normally.

---

# Participant-Based Goal Routing

Goals use the `participants` field to control which agents and users can execute them.
The goal-selector filters candidates based on the current agent's identity (`AGENT_NAME`).

**Values:**
- `[agent]` — any agent can execute (default, backward compatible wildcard)
- `[user]` — requires user action (agent skips entirely)
- `[agent, user]` — collaborative, any agent + user
- `["alpha"]` — only the agent named "alpha" can execute
- `["bravo"]` — only "bravo" can execute
- `["alpha", "bravo"]` — either alpha or bravo (explicit multi-agent)
- `["alpha", "user"]` — alpha + user collaborative

**Rule**: `"agent"` is the wildcard — it matches any agent. Specific agent names are restrictive.
If a goal's participants contain specific names but NOT `"agent"`, only named agents see it.

**Goal-selector behavior**:
- COLLECT phase: ineligible goals are filtered out (never scored)
- SCORE phase: eligible goals get `agent_executable: +2` (weight 0.8 → +1.6 effective)
- Bottleneck trace: ineligible goals report `"OTHER AGENT (alpha)"` or `"NEEDS USER"`

### User-Leg Scope (`user_leg_scope`)

When `participants` contains `user`, a goal SHOULD declare `user_leg_scope` — a
single string naming what the user would otherwise have to approve. The selector
and `guard-349@ayoai-mind` match this string against standing grants in
`world/conventions/capability-routing.md` to decide whether a grant already
authorizes the goal (in which case it routes as pure-agent).

**Valid values** (single source of truth: `VALID_USER_LEG_SCOPES` in
`core/scripts/aspirations.py`; read the set there, this file does not copy it).
Every value carries one explicit class in `core/scripts/gates/user_leg_scope.py`,
and `core/scripts/tests/test_user_leg_scope_classification.py` fails when one has
none: decision-like (`DECISION_LIKE_SCOPES`: the user's judgment is the
deliverable, listed individually under /open-questions "Decisions Needed"),
mechanical (human hands, no judgment) or posture (an owner stance already
decided). Each value's class and reason, and the candidates left out:
`core/config/rationale/user-leg-scope-verdict-split.md`.

Extend when a new *kind* of user approval is recognized as a category (whether
or not a matching grant exists yet). Keep vocabulary closed to prevent sprawl:
add a value here first, then — if appropriate — a matching grant row in
`capability-routing.md`. The two vocabularies must stay locked on the matching
direction (every scope a grant lists must exist here).

**Backward compatibility**: the field is optional. Legacy goals without
`user_leg_scope` still work; `aspirations-add-goal.sh` emits a stderr WARN
(not a block) when `user` is in `participants` and the field is absent.
Guard-349 falls back to prose recognition in that case. Backfill via
`aspirations-update-goal.sh <goal-id> user_leg_scope <scope>`.

### Blocker Reference Schema (`blocker_ref`)

Every narrative `defer_reason` MUST be paired with a structured `blocker_ref`
so the quiescence gate can distinguish genuine external gating from narrative
laundering ("awaiting user feedback" on every deep goal to qualify for long
sleep). Enforced at write time by `aspirations.py cmd_update_goal` — missing
ref → exit 1 unless `--force-unstructured-defer "<justification>"` is passed
(which logs to `world/blocker-gate-overrides.jsonl` and disqualifies the goal
from quiescence eligibility).

**Field shape**:

```yaml
blocker_ref:
  # --- core keys (always present after validation) ---
  type:         <enum — see BLOCKER_REF_TYPES>
  external_id:  <string — observable identifier the next wake-cycle can probe>
  state_hash:   <string or null — optional snapshot for wake-miss detection>
  created_at:   <ISO 8601 timestamp, auto-populated>
  expires_at:   <ISO 8601 timestamp, auto-populated from per-type TTL>
  # --- promoted optional keys (present only when supplied) ---
  unblock_goal: <goal-id or board-msg ref — the thing whose completion clears this>
  why:          <free text — human-readable rationale>
  owner:        <agent name — deploy-hold reservations ONLY: who is accountable for
                 renewing or clearing this hold. REQUIRED on deploy-hold:* refs
                 declared after the 2026-08-26 cutoff; optional elsewhere>
  released_branches:
                <map, deploy-hold reservations ONLY — the owner's explicit per-branch
                 release: {"<branch>": {"released_by": "<owner>", "released_at": "<iso>"}}>
  first_created_at:
                <ISO 8601 — the FIRST declaration, carried through renewals and re-stamps
                 (deploy-hold renewals, g-115-15343; credentials-required re-probe
                 re-stamps, g-115-3172). Absent means created_at is the first one>
```

**Key vocabulary is closed (g-115-3532).** `validate()` accepts exactly the keys
above. Three input aliases fold onto their canonical spelling — `unblocking_goal`
and `unblocking_goal_id` → `unblock_goal`, `reason` → `why`, `ref` →
`external_id` — and an explicit canonical key wins over its alias. **Any other
key is REFUSED, not silently dropped** (`blocker_type` → use `type`;
`blocking_goal` → use `unblock_goal`; `blocker_id` → use `external_id`;
`denied_action` / `principal` / `probe` → put it in `why`). Refusing is
deliberate: absorbing variants one at a time is how a vocabulary reaches five
spellings, which is exactly how this schema got into the state described below.

`unblock_goal` and `why` are PROMOTED rather than stripped because a live reader
consumes them — `blocked-signal-resolution-check._resolve_blocker_ref` resolves
a ref via `unblock_goal`, so stripping it would convert a resolvable block into
an opaque one.

`owner` and `released_branches` are the deploy-hold reservation pair, and both are
read by `world/scripts/deploy-hold-check.sh` (the promotion rule above — a key
earns its place by having a live reader — is what admits them).

`released_branches` (g-115-9768) is how a hold OWNER releases one branch of their
own hold without clearing it. The check downgrades HELD -> CLEAR when
`DHC_PUSH_TARGET` names a released branch, and refuses to otherwise: a release
whose `released_by` is not the ref's `owner` is IGNORED by the reader and REFUSED
by this gate, and `main`/`master` can never be released at all because that branch
IS the deploy surface the hold protects. **Any text-scan hit on an active hold
voids `released_branches`**, even a hit on the goal that carries the reservation:
the verdict stays HELD, and the check's report gives the reason on an `owner
branch release NOT applied` line (g-374-1336). It is a map keyed by BRANCH rather
than a list of PRs deliberately — a branch is a PREDICATE ("anything targeting dev"), so an
artifact created after the release still inherits it, which is the enumeration trap
guard-3491@ayoai-mind exists to prevent.

> **`owner` was absent from the field-shape block above until 2026-09-12**, having
> been promoted on 2026-08-26 without the doc half landing. That mattered more than
> a missing line usually would, because this block is NORMATIVE and closed — it is
> immediately followed by "Any other key is REFUSED, not silently dropped" — so the
> omission actively told a reader that `owner` would be refused, when in fact it is
> REQUIRED on a post-cutoff `deploy-hold:*` ref. Corrected in passing while adding
> `released_branches`; the pre-existing gap is noted rather than quietly folded in,
> because the two keys were added by different goals.

> **AUTO-POPULATION CAVEAT — RESOLVED for the write path (g-115-3532,
> 2026-07-27).** "Auto-populated" was previously a claim about ONE write path
> and FALSE for the others: population happens inside
> `gates/blocker_ref.validate()`, which was reached ONLY via the `--blocker-ref`
> flag (CLI) / `X-Mind-Blocker-Ref` header (daemon). A DIRECT field write —
> `aspirations-update-goal.sh <id> blocker_ref '<json>'` — landed verbatim with
> no validation, no normalization and no TTL.
>
> Measured consequence (2026-07-27, g-115-3505): of 11 live blocked goals
> carrying a dict `blocker_ref`, exactly ONE matched `validate()`'s output
> shape and 6 carried no `expires_at` at all. A ref with no `expires_at` never
> TTL-expires, so the auto-conversion promised in "Expiry behavior" below could
> never fire for it.
>
> **Both** write paths now normalize: `aspirations.py cmd_update_goal` and
> `mind_api/src/endpoints/aspirations_write.py` route a direct dict write
> through the same `validate()` (guard-330@ayoai-mind — every write path calls its
> full-record validator). Regression-pinned by
> `core/scripts/tests/test_blocker_ref_write_path_normalization.py`.
>
> **Two gaps remain — do NOT assume a stored ref is canonical.** (1) A
> bare-STRING `blocker_ref` is still a live reader-supported shape and is
> deliberately out of scope here (tracked in g-115-3313). (2) Stored refs are
> not re-validated on read, and the live corpus predates this fix: 4 `type`
> values in use are absent from `BLOCKER_REF_TYPES` (`resource-contention`,
> `coordination`, `upstream_artifact_unpushed`, plus one ref with no `type` at
> all), so those refs would be REFUSED if rewritten today. Enum reconciliation
> + backfill of the untimed refs is tracked in **g-115-3543**.
>
> `quiescence-gate.py` C3 treats an ABSENT `expires_at` as disqualifying
> (absent is not "not yet expired" — guard-487@ayoai-mind: a suppression gate fails
> CLOSED), so quiescence stays denied until the backfill lands.

**`type` enum** (single source of truth: `BLOCKER_REF_TYPES` in
`core/scripts/gates/blocker_ref.py` — `aspirations.py` imports it, it does not
define it. That module's header lists the 5 sites a new type must be added to,
including its `BLOCKER_REF_TTL_HOURS` entry, which is keyed BY type):

| Type | Meaning | `external_id` conventions |
|------|---------|---------------------------|
| `infrastructure` | Named infra component down (cloud provider, remote storage, service endpoint) | component name + date, e.g. `remote-storage:2026-04-21` |
| `resource` | Shared resource contention (lock, quota, rate-limit) | resource identifier |
| `user_action` | Genuinely human-only action (see `.claude/rules/capability-before-user.md`) | pending-question ID, e.g. `pq-abc-123` |
| `credentials-required` | Missing credential the agent cannot provision | credential name; name the env key (e.g. `credential SERVICE_API_KEY`) so an expired ref can be re-probed |
| `security-trust` | Security review the agent cannot self-grant | review ticket / decision ID |
| `physical-hardware` | Hardware action (reboot, cable, hardware token) | hardware asset ID |
| `partner-response` | Waiting on another agent's reply on the board | board msg ID, e.g. `msg-20260421-...` |
| `external-service` | Scheduled external probe / API call | probe ID |

**Per-type TTL** (single source: `BLOCKER_REF_TTL_HOURS` in
`aspirations.py`). On expiry the blocker auto-converts to an Unblock goal
via `aspirations-precheck` Phase 0.5b re-probe, disqualifying quiescence:

| Type | TTL (hours) | Rationale |
|------|-------------|-----------|
| `partner-response` | 72 | Matches `handoff_aging.escalate_hours` in `aspirations.yaml` |
| `external-service` | 24 | External probe should be re-scheduled within a day |
| `user_action`, others | 120 | Matches existing `defer_reason_timeout_hours` |

**`credentials-required` expiry is a re-probe trigger, not a verdict** (g-115-3172).
`credential-defer-recheck.py` (precheck Phase 0.5b.9) re-probes every `credentials-required`
ref that is past `expires_at` on a blocked, pending or in-progress goal, using the env key
the ref names in `why` or `external_id` (or the goal's `defer_reason`); `credential
SERVICE_API_KEY` is the shape its extractor reads. Present: the goal returns to pending, the
ref is cleared, and a board correction carries the probe evidence. Absent: the ref is
re-stamped, with a fresh `created_at` and `expires_at`, the first assertion kept in
`first_created_at` and the evidence in `why`, so a ref's age means last-verified, not
first-asserted. A ref naming no probeable key, a probe fault or a refused write changes
nothing: today's clock behaviour stands. The other types keep their expiry semantics
unchanged. The structured `credential_source_enumeration` is not stored on the ref
(`validate()` drops it by design); the re-probe's one-source enumeration is recorded in
`world/credential-defer-recheck-metrics.jsonl`.

**Callers that write `blocker_ref`**:
- `aspirations.py cmd_update_goal` — when `field == defer_reason` and value is non-null and non-structured-prefix. Pass `--blocker-ref '<json>'`. Minimum shape: `{"type":"<enum>","external_id":"<id>"}`; `state_hash`, `created_at`, `expires_at` auto-populate.
- `create-blocker.py` — emits `blocker_ref` on the `known_blockers[i]` WM entry AND on its JSON stdout. `--external-id` required for `partner-response` and `external-service` types; synthesized as `<failure_skill>:<goal_id>` for other types if not provided.
- `credential-defer-recheck.py` — re-stamps (a payload without `created_at`/`expires_at`, which `validate()` stamps) or clears (`null`) an expired `credentials-required` ref after a live env-key re-probe, restoring a blocked goal to pending first (g-115-3172).

**Callers that read `blocker_ref`**:
- `goal-selector.py collect_blocked()` — surfaces `blocker_ref` (None if absent) on every blocked-entry dict. Infrastructure blocks prefer the `known_blockers[i].blocker_ref` over the goal's own.
- `quiescence-gate.py check` — iterates blocked entries and rejects eligibility when ANY entry has `blocker_ref == None` or `blocker_ref.expires_at` in the past. Invoked from `aspirations-all-blocked` Step B6.5 before the B7 backoff ladder; `verify-wake` counterpart runs from `aspirations` Phase -0.5e' after sleep to detect state drift.
- `credential-defer-recheck.py` — picks up `credentials-required` refs past `expires_at` on blocked, pending and in-progress goals and re-probes them (g-115-3172).

**Structured-prefix bypass**: defer_reason values starting with
`STRUCTURED_DEFER_PREFIXES` (`precondition_unmet:`, `blocked_on_dependency`,
`Circuit breaker:`, `human_blocked:`, `member_paused:`) skip both the capability-gate AND the
blocker_ref gate. Those are machine-written state markers from the framework
itself, not narrative claims about external signals.

`human_blocked:` (added 2026-06-25 by g-115-1646) is one of TWO members that
are NOT self-clearing — `member_paused:` (added 2026-09-04 by g-369-30) is the
other, and this sentence said "the one" until that landed. It behaves
differently enough to be worth stating here: it marks a genuinely non-agent-provisionable human gate (an approval
click, outside counsel, a credential only a person can grant), so it is
exempt from the 120h defer fall-through in `collect_candidates` /
`collect_blocked`. It stays suppressed-from-selector AND counted-in-blocked,
which is what lets quiescence fire during a human-gated plateau instead of
the goal re-surfacing every iteration. User-surfacing is preserved by the
precheck `human_blocked` age-escalation, not by re-selection.

Do not read the bypass as a licence to route work to a human — it is the
opposite. `.claude/rules/capability-before-user.md` and
`.claude/rules/reclaim-routed-work.md` still govern whether the gate is real,
and a `human_blocked:` defer is subject to the same RULE-axis re-check as any
other routing-away decision: a standing grant can retire the reason while the
condition remains perfectly true.

`member_paused:` marks a MEMBER-initiated pause or decline from the published
Planned board (`planned_verbs.py`). It shares the never-auto-clears property
for a different reason: the 120h fall-through exists to re-probe defers whose
premise is a WORLD condition, and no probe can answer "does the member still
want this paused" — an expiring pause would silently resume work a member
explicitly stopped. Only the member's own inverse verb clears it. Note the
asymmetry with `human_blocked:`: that one is surfaced by the precheck
age-escalation because a human gate should be chased; a member pause should
NOT be, and `collect_blocked` labels it `Member-paused` rather than
`Human-blocked` so it does not enter that lane.

(This paragraph is late by 36 days. `test_structured_prefixes_published`
exists specifically to force a docs update when the tuple changes, went red
the day `human_blocked:` landed, and nobody saw it — nothing ran that file.
See g-115-3748.)

**Override ledger**: `world/blocker-gate-overrides.jsonl` receives one record
per `--force-unstructured-defer` (fields: `timestamp`, `agent`, `source`,
`goal_id`, `defer_reason`, `justification`, `which_checks_bypassed`). Same
append-only shape as the existing `blocker-create-gate.py` and
`capability-gate.py` overrides — a single audit trail.

### Straggler-Aware Goal Reallocation

Goals targeted at a specific agent can be marked `reallocatable: true` to allow other agents
to pick them up if the targeted agent hasn't claimed them within `reallocation_hours` (default 8,
configurable in `aspirations.yaml` → `multi_agent.reallocation_hours`).

- `reallocatable`: `true`/`false` (default: `false`) — whether this goal can be picked up by
  non-targeted agents after the reallocation window.
- The window is measured from the goal's `created` timestamp (or parent aspiration's `created`).
- Once the window expires and the goal has no `claimed_by`, any agent can execute it.
- Based on ["Language Model Teams as Distributed Systems"](https://arxiv.org/abs/2603.12229)
  Finding 5: decentralized teams dynamically reallocate straggler work.

---

# Output-Passing Dependencies (`depends_on`)

For cross-agent workflows where a downstream goal needs the factual output of an
upstream goal, use `depends_on` alongside `blocked_by`. Based on arXiv 2603.28990:
downstream agents that see factual completed outputs outperform those seeing
intentions or status by +44%.

```yaml
depends_on:
  - goal_id: "g-005-01"
    expects: "List of discovered API endpoints"
  - goal_id: "g-005-02"
    expects: "Test coverage report for auth module"
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| goal_id | string | yes | ID of the prerequisite goal (must also appear in `blocked_by`) |
| expects | string | no | Human-readable description of what output this goal needs from the dep |

**Rules:**
- Each `depends_on.goal_id` MUST also appear in `blocked_by` (structural consistency)
  — **enforced at the goal-ADD sites** (daemon and CLI) by
  `core/scripts/gates/depends_on_consistency.py` since 2026-08-20, g-115-6979.
  It had gone unenforced for the life of the field: `aspirations.py::validate_goal`
  carried the check, but the daemon's `_validate_goal` subset omits it and under
  `no-python-cli-fallback` the daemon IS the live write path — the same orphaning
  that produced the prose-verification false-negatives (g-115-1440). Measured over
  2771 live goal records: 6 non-empty `depends_on` carriers, **exactly 1 conforming**;
  4 used bare id strings rather than `{goal_id, expects}` objects.
- **These two fields are not interchangeable, and the difference is the whole point.**
  `blocked_by` SEQUENCES — `goal-selector.py` reads it and only it (zero occurrences
  of `depends_on` in that file), so a prerequisite named nowhere else suppresses
  nothing and the goal is offered as if unblocked. `depends_on` carries the
  output-passing payload for the injection protocol below. A goal written with
  `depends_on` alone LOOKS sequenced and is not (guard-4554@ayoai-mind).
- Do NOT resolve that by teaching the selector to read `depends_on`. Its predicate
  tests membership against `done_ids`, a **set** in `goal-selector.py`, and a
  `{goal_id, expects}` dict is unhashable — a union raises `TypeError` on the first
  dict-shaped carrier it scores, crashing the fleet's mandatory selection entry
  point rather than suppressing anything.
- The gate is wired at ADD sites ONLY, never in `_validate_goal`. Pre-existing
  violators must stay mutable: routing it through `update_goal`'s in-lock candidate
  validation would make every status change on them fail. Same reasoning as
  `_assert_no_invalid_checks`.
- When a dependency resolves, the verify skill reads the `handoff` board message for the
  completed goal and prepends the factual output to the dependent goal's description
  as a `## Predecessor Output` section
- See `aspirations-verify/SKILL.md` "Unblock Dependent Goals" for the output injection protocol

---

# Review Gate Fields

Async peer review for code-change goals. Set by the executing agent after Phase 5 verify,
picked up by the reviewing agent during idle/all-blocked board scans.

- `review_requested`: ISO 8601 timestamp or `null` — set when a completed world goal with
  code changes posts a `review-request` to the coordination board (Phase 5.7).
- `review_completed`: ISO 8601 timestamp or `null` — set when the reviewing agent finishes
  reviewing the experience trace and approves or flags issues (Step B0 board scan).
- Both fields are informational — goals are NOT blocked pending review. Review is async.
- Set via: `aspirations-update-goal.sh --source world <goal-id> review_requested <timestamp>`
- See `coordination.md` Review Gate section and `aspirations/SKILL.md` Phase 5.7 + Step B0.

# Self-Abstention Field

When an agent determines it cannot add genuine value to a goal (capability mismatch),
it records this via the `abstained_by` field. Based on arXiv 2603.28990: 8.6% voluntary
abstention rate in the top model improves overall system quality.

- `abstained_by`: string or `null` — agent name that abstained. The abstaining agent's
  goal-selector skips this goal; other agents see it normally.
  Expires after `abstention_timeout_hours` (default 72h) — script-enforced in goal-selector.py.
- `abstained_at`: ISO timestamp — when abstention was recorded. Required for expiry.
  If missing (legacy), abstention expires immediately (fail-open).
- `defer_reason_set_at`: ISO timestamp — when defer_reason was set. Required for expiry.
  defer_reason without deferred_until expires after `defer_reason_timeout_hours` (default 120h);
  a `precondition_unmet:` one mostly sooner (§ Deferred Goal Fields).
  If missing (legacy), deferral expires immediately (fail-open).
- `defer_first_set_at`: ISO timestamp or `null` — when the CURRENT defer episode FIRST
  started (g-115-14583). Stamped once by the defer_reason cascade in both writer doors
  and never moved by a re-affirmation or a reason rewrite; cleared to `null` when the
  defer clears. The stalled-goal ratchet reads it as a stall clock, so re-stating the
  reason cannot reset a measured stall. 0 live at introduction BY CONSTRUCTION (a
  going-forward stamp); rows deferred before the fix carry none and their
  `defer_reason_set_at` is still read.
- `blocked_since`: ISO timestamp or `null` — when the goal's `blocked_by` list was first
  populated with unresolved dependencies. Required for dependency timeout expiry. Set
  automatically when `blocked_by` is non-empty by the daemon's `add`, `add_goal` and
  `update_goal`, and by `cmd_update_goal`; a whole-aspiration `goals` rewrite
  (`aspirations-update.sh`) does not set it. If missing, the goal stays blocked (fail-closed since
  g-115-1344); past the timeout a goal stays blocked while any unmet dependency is open, and runs
  fail-open only once every unmet dependency has ended without completing.
  Cleared to `null` when `blocked_by` becomes empty.
- Set via: `aspirations-update-goal.sh <goal-id> abstained_by <agent_name>` + `abstained_at <timestamp>`
- See `aspirations-select/SKILL.md` Phase 2.55 for the abstention check protocol

---

# Closure-Stands Field (`closure_stands`)

The adjudication memory of the closed-against-own-note report lane
(`core/scripts/closed-against-own-note-check.sh`, g-115-11252). That lane flags a TERMINAL
goal whose own `outcome_note`/`progress_note` carries a not-done marker. When a reader settles
a flag as a false positive, this field records it, so the next run shows the flag as settled
instead of re-deriving it from scratch.

- `closure_stands`: dict `{marker-label: reason}` or `null` — "this closure stands despite that
  label". Labels are the detector's own vocabulary (`KNOWN_LABELS` in
  `core/scripts/closed_against_own_note.py`: `reopened`, `do-not-close`, `criteria-unmet`,
  `not-yet-applied`, `still-open`, `not-done`, `remains-open`); a reason is a non-empty string.
- Set via: `aspirations-update-goal.sh --source world <goal-id> closure_stands '{"reopened": "<why the closure stands>"}'`.
  Clear it with `closure_stands null` when the goal is reopened and closed again: an entry
  adjudicates the closure that existed when it was written.
- Effect is REPORT-ONLY. A covered flag stays listed and counted in `flagged`, tagged
  `[adjudicated: <labels>]`, and leaves only the `novel` count; a label the entry does not name
  stays novel. `--known <goal-id>,...` is the one-off form. An entry the reader cannot use (not a
  dict, unknown label, blank reason) is named on stderr and ignored, never dropped silently.
- The close-time gate (`close-review-gate.py`) never reads it: a closer must not be able to
  quiet its own gate.
- Why a field and not a line in a note: the notes are the surface the detector scans, so a
  verdict written there quotes the marker it dismisses and adds hits (guard-4649@ayoai-mind).

---

# Intended-Agent Routing Hint (`intended_agent`)

Optional routing **hint** suggesting which agent should ideally claim a goal.
Distinct from `participants`:

- **`participants`** controls ELIGIBILITY — who is allowed to execute. Restrictive.
- **`intended_agent`** is a PREFERENCE — who the goal-routing taxonomy thinks should take it. Advisory; the goal-selector may use it to bias scoring without restricting access.

The two can disagree on purpose. A goal with `participants: ["agent"]` (any
agent eligible) AND `intended_agent: "zeta"` is open to all but routes to zeta
first. This separation lets work overflow naturally when the preferred agent
is busy (per `world/conventions/agent-lanes.md` "Open Lanes" overflow row)
without changing the eligibility schema.

## Field

```yaml
intended_agent: null              # default — no routing hint, current fall-through
intended_agent: "alpha"           # routes to alpha first (any in ACTIVE_AGENTS)
intended_agent: "bravo"
intended_agent: "zeta"
intended_agent: "either"          # explicitly ambiguous — selector ignores hint
```

## Valid values

Single source of truth: `VALID_INTENDED_AGENTS` in `core/scripts/aspirations.py`.
Currently `{alpha, bravo, zeta, either}`. Kept in lockstep with
`ACTIVE_AGENTS` in `core/scripts/capability-route-gate.py`. When a new
agent is added to the team, BOTH constants must update together.

## Population

- **Automatic (creation-side)**: the daemon's `add_goal` runs
  `gates/capability_route.py` (g-282-04) when the field is absent and stores
  the gate's `intended_agent` output. Gate is permissive — returns `"either"`
  when uncertain, so legacy/edge-case goals are unrouted.
- **Manual**: goal authors can set the field explicitly via the JSON payload
  passed to `aspirations-add-goal.sh`, or via
  `aspirations-update-goal.sh <goal-id> intended_agent <value>`.
- **Override**: when the field disagrees with the gate's classification, the
  author's manual value wins; the gate's suggestion is recorded for audit
  (g-282-07 wires the override-ledger).

## Selector behavior

The goal-selector (`goal-selector.py`) reads `intended_agent` and applies a
soft scoring bias when set (g-282-05 wires this in). Goals where
`intended_agent == AGENT_NAME` get a small positive bonus; goals where
`intended_agent` is set to a different active agent get a small penalty.
`"either"` and `null` contribute zero. The bias never reduces a goal to
zero candidacy — eligibility comes from `participants`, not from this hint.

## Validation

`validate_goal()` in `aspirations.py` rejects values outside
`VALID_INTENDED_AGENTS` (unless `null`). The check exits 1 with a clear
error — same pattern as `user_leg_scope` and `abstained_by` validation.

## Backward compatibility

Field is optional and defaults to `null`. Existing goals without
`intended_agent` continue to score and execute exactly as before. The
g-282-06 backfill goal will populate the field on existing pending goals
via the gate.

## Cross-references

- `world/conventions/agent-lanes.md` — the taxonomy this field implements
- `core/scripts/capability-route-gate.py` — the classifier that produces values
- `g-282-04` — creation-side wiring (aspirations.py add-goal invokes gate)
- `g-282-05` — selection-side wiring (goal-selector.py reads field)
- `g-282-06` — backfill of existing pending goals
- `g-282-07` — explicit `--cross-lane` override + audit ledger

---

# Inner Refinement (`inner_refinement`)

Optional Self-Refine inner loop (Madaan et al., *Self-Refine: Iterative
Refinement with Self-Feedback*, arXiv 2303.17651; BRD Layer-1 Gap 4,
g-306-10). When set on a goal, Phase 4 execution runs a bounded
generate -> same-LLM critique -> regenerate loop on the goal's primary
artifact before handing off to Phase 5 verify. Default OFF: a goal without
this block (or with it `null`) executes exactly as before.

## Field

```yaml
inner_refinement: null                       # default - OFF, no inner loop
inner_refinement:
  max_iters: 3                               # int in [1, 5]; the refinement pass cap
  satisficed_when: "all verification.outcomes met by the draft"  # non-empty stop predicate
```

## Semantics

When `inner_refinement` is set, after the primary action produces a first
draft of the goal's artifact, execution loops:

1. **Generate** - produce (or carry forward) the current draft.
2. **Critique** - the SAME LLM critiques the draft against the goal's
   `verification.outcomes` (and `verification.checks` where present),
   naming concrete gaps. No external grader; the model judges its own work.
3. **Regenerate** - revise the draft to close the named gaps.

The loop stops at the FIRST of:
- `satisficed_when` is met (the model judges the predicate true), OR
- `min(max_iters, INNER_REFINEMENT_MAX_ITERS_CAP)` passes are exhausted.

The clamp to `INNER_REFINEMENT_MAX_ITERS_CAP` (currently 5, defined in
`core/scripts/aspirations.py`) is the structural termination guarantee:
the loop can never run more than CAP passes regardless of the stored
`max_iters` value, so it always terminates.

## Worked example (one artifact)

Goal: "Draft the retry-policy paragraph for the deploy runbook" with
`verification.outcomes: ["names the backoff base", "names the max attempts",
"names the give-up action"]` and
`inner_refinement: {max_iters: 3, satisficed_when: "all three outcomes named"}`.

- Pass 1 draft: "Retries use exponential backoff." Critique: backoff base
  unstated; max attempts missing; give-up action missing. Not satisficed.
- Pass 2 draft: "Retries use exponential backoff (base 2s) up to 5 attempts."
  Critique: give-up action still missing. Not satisficed.
- Pass 3 draft: "...up to 5 attempts; on exhaustion the deploy is rolled
  back and an Unblock goal is filed." Critique: all three outcomes named.
  Satisficed -> stop (before max_iters reached).

The artifact improved monotonically across passes and the loop terminated on
the stop predicate, not the cap. Had the predicate never been met, the
`max_iters=3` clamp would have stopped it after pass 3 anyway - the
termination guarantee that the bounded test in
`core/scripts/tests/test_inner_refinement_validation.py` pins.

## Validation

`validate_goal()` in `core/scripts/aspirations.py` enforces, when the field
is present and non-null:
- `inner_refinement` is a dict (else ValueError)
- `max_iters` is an int (not bool) in `[1, INNER_REFINEMENT_MAX_ITERS_CAP]`
- `satisficed_when` is a non-empty string

This validation is **CLI-only by design** - it follows the same optional-field
pattern as `reallocatable`, `abstained_by`, and `intended_agent`, all of which
validate in the CLI `validate_goal` only. The daemon `_validate_goal`
(`mind_api/src/endpoints/aspirations_write.py`) deliberately validates a
minimal subset (id/status/recurring/interval) per guard-547@ayoai-mind; optional-field
validation is not duplicated there. Because the termination guarantee lives in
the execution-side clamp (not in validation), it holds regardless of which
write path created the goal.

## Backward compatibility

The field is optional and defaults to OFF. Goals without `inner_refinement`
(every existing goal) score and execute exactly as before - the Phase 4
execution path checks for the block and no-ops when it is absent or null.

## Cross-references

- `g-306-10` - this field's implementing goal (BRD Layer-1 Gap 4)
- Self-Refine, arXiv 2303.17651 - the generate/critique/regenerate method
- `core/scripts/aspirations.py` - `INNER_REFINEMENT_MAX_ITERS_CAP` + `validate_goal` block
- `core/config/execute-branches/inner-refinement.md` - the execution loop (clamped to CAP), read by `.claude/skills/aspirations-execute/SKILL.md` Phase 4
- `core/scripts/tests/test_inner_refinement_validation.py` - bounded validation + termination test
- guard-547@ayoai-mind - the CLI/daemon validation split this field's CLI-only validation respects

---

# Optional Outcome & User-Signal Fields

All optional. Absent fields have zero effect on scoring; the scorer skips the
corresponding dimension. Introduced to close three feedback-loop gaps
(Tranche A scaffolding — see `world/reasoning-bank.jsonl` rb-390@ayoai-mind):

1. **Work-mix skew** — no field telling the selector what kind of work a goal
   represents, so framework maintenance accumulates gravity unopposed.
2. **Process-vs-outcome divergence** — no pointer from a goal to the
   business-layer signal it should move.
3. **User signal blindness** — email replies, directives, and 48h silence on
   user-gated goals produce no reweighting.

## Goal-level fields

- `work_class`: one of `framework`, `strategic`, `hygiene`, `pm_analysis`,
  `research`, `product`. Populated by goal creators; used by the selector's
  `class_balance_bonus` dimension to pull under-represented classes up when
  the last-N-goals distribution drifts from
  `aspirations.yaml → class_balance.targets`. Existing goals default to
  `unclassified` and are excluded from the balance computation until
  reclassified. (`product` — domain/product-repo work — was omitted from this
  list while being the live majority value: 456 goals at the 2026-08-21
  selection-stack review census, more than any documented class.)

- `user_thread_id`: **RETIRED 2026-04-24 (g-252-03 / commit 95e4df6)** — string or `null` — was a stable
  identifier for a conversation thread this goal belongs to. Path A
  scoring contribution removed from `goal-selector.py`; field still
  present in goal records for historical/audit purposes only. Decision
  to fully remove deferred to 2026-05-07 re-audit (g-252-05); if Path B
  (criterion 7d `user_signal_boost`) still works post-audit, this entry
  will be removed entirely. Original semantics: sources were email
  `Message-ID` prefix, pending-question `id`, `/respond` directive `id`;
  goals with the same `user_thread_id` were boosted together when the
  scanner detected a reply or new directive on that thread.

- `user_signal_last`: ISO timestamp — most recent user signal on this
  goal's thread. Nothing writes it today (`world/scripts/user-signal-scan.sh`
  writes only the session snapshot). Nothing in this repo reads it: Path B
  (`user_signal_boost`, criterion 7d) takes its goals from
  `silent_48h_goal_ids` in the session's `user-signal-snapshot.yaml`, which
  `user-signal-refresh.py` writes at every iteration close.

- `user_signal_kind`: **RETIRED 2026-04-24 (g-252-03 / commit 95e4df6)** — one of `reply`, `directive`,
  `silence_48h`, `override`, `null`. Path A scoring contribution removed
  from `goal-selector.py`; field still present in goal records for
  historical/audit purposes only. Decision to fully remove deferred to
  2026-05-07 re-audit. Original semantics: controlled the sign of the
  scorer boost — `reply` and `directive` pulled UP, `silence_48h` pushed
  DOWN while spawning an escalation branch.

- `outcome_signal_source`: string pointer to the business-layer number
  this goal claims to move. Format: `<kind>:<locator>` where `<kind>` is one
  of `git`, `ci`, `api`, `metric` and `<locator>` is a kind-specific path —
  e.g. `git:<owner>/<repo>`, `ci:workflow/<filename>`, `api:<service>/<endpoint>`,
  `metric:<metric_name>`. Domains supply their own concrete locators. Read by
  `strategic-pulse-detectors.py`, which counts a completed goal that carries it
  as having moved its aspiration's objective. The completion report's Outcome
  Delta section reads the world's `outcome-metrics.yaml` instead. A cap at
  MEDIUM for aspirations whose goals all lack this pointer was planned and
  never built.

- `product_outcome`: optional string (g-353-57) — one sentence naming the product
  outcome the work serves. Never required and never a refusal (invariant I2 of
  `world/conventions/goal-intake-management.md`): a goal filed without it files exactly
  as before. Read by `groom.py`: each bite row carries `product_outcome: true|false` and
  `promote_order` lists the product_outcome-bearing candidates ahead of the rest, so
  naming the outcome only ever moves a candidate up (one whose `deferred_until` is still
  ahead is left out of it, g-353-13519). Routing never reads it
  (`gates/intake_route.py`), so a goal in an exempt-origin lane files exactly as it did.
  Registered in `_goal_fields.GOAL_KNOWN_FIELDS`; until it was, a filing that carried it
  was refused `unknown_goal_field`. Distinct from `outcome_signal_source`, which locates
  the number a goal moves.

- `serves_outcome`: optional string (g-391-63), the id (`oc-NNN`) of the outcome-ledger
  entry this goal exists to raise. Set it on the goal that takes up the next proof attempt.
  Read by `outcome-ledger.sh status`, which prints `NO SUCCESSOR` for an outcome whose
  newest evidence is below its required level until a live proving-lane goal filed since
  carries it (`outcome-ledger.md` § "Successor link").

## Aspiration-level fields

- `internal_infrastructure`: boolean — meant as the opt-out from that cap, for
  framework-maintenance aspirations that have no product-layer signal. Nothing
  reads it.

## Producer / consumer

| Field | Written by | Read by |
|-------|-----------|---------|
| `work_class` | goal authors (agents, user directive) | `goal-selector.py` class_balance_bonus |
| `user_thread_id` | goal authors when goal originates from a user signal | _retired 2026-04-24 (g-252-03)_ — historical only |
| `user_signal_last` | _nothing_ | _nothing in this repo_ |
| `user_signal_kind` | `user-signal-scan.sh` | _retired 2026-04-24 (g-252-03)_ — historical only |
| `outcome_signal_source` | goal authors | `strategic-pulse-detectors.py` |
| `internal_infrastructure` | aspiration authors | _nothing_ |
| `product_outcome` | goal authors (optional) | `groom.py` bite rows and `promote_order` (promotion criterion) |
| `serves_outcome` | goal authors (the next proof attempt) | `_outcome_ledger.census` (`outcome-ledger.sh status`) |

## Set via

Per goal-schemas convention, all are writable via `aspirations-update-goal.sh`:

```
aspirations-update-goal.sh <goal-id> work_class strategic
aspirations-update-goal.sh <goal-id> user_thread_id "msg-abc-123"
aspirations-update-goal.sh <goal-id> outcome_signal_source "ci:workflow/deploy.yml"
aspirations-update-goal.sh <goal-id> serves_outcome oc-001
```

Aspiration-level `internal_infrastructure` is set via
`aspirations-update.sh` with the full aspiration JSON.

---

# Dependency-Pull Signal (`pull_signal`)

Optional EVENT-keyed lift for a consumer goal (g-115-6590, 2026-08-17). Every
anti-starvation term in `goal-selector.py` is TIME-keyed — `recurring_urgency`,
`starvation_boost`, the bounded drain lane, the monitor interval arm — so a goal
that exists to CONSUME a dependency could only ever fire on its own interval,
never at the moment the dependency actually landed. Its urgency lives in the
PRODUCER's event, which the scorer never saw. A producer stamps `pull_signal` on
the consumer goal when the dependency materializes; `apply_pull_boost` turns that
event into rank. Default absent: a goal without this field scores exactly as
before.

## Field

```yaml
pull_signal: null                            # default - no pull, no boost
pull_signal:
  set_at: "2026-08-17T23:00:00"              # REQUIRED, naive ISO (TZ=UTC fleet-wide)
  by: "alpha/box-a"                          # who/where set it, for audit
  reason: "carrier ref, 4 framework files"   # what materialized, one line
```

## Semantics

A signal is LIVE when `set_at` parses and its age is within
`pull_boost.max_age_hours` (default 24h), tolerating up to 1h of clock skew ahead
of the reader. A live signal adds `pull_boost.boost` (default 4.0) to the goal's
score in a post-scoring pass, recorded as `breakdown.pull_boost` and
`raw.pull_signal_age_hours`.

**Boost sizing is measured, not chosen** (guard-1895@ayoai-mind (2)). `exploration_noise` is
~U(0, 1.210) applied to 99.6% of candidates (measured, 1163 candidates,
2026-08-17), with 44 candidates inside one noise width of the deterministic top.
Any lift smaller than the noise width changes almost nothing WHILE LOOKING LIKE A
FIX. The default clears the noise plus the 2-point acceptance gap, and stays
below the 4.5 one 3.0-raw directive adds at the seed weight (a reference point,
not a ceiling: `directive_boost` is an unclamped sum, g-115-11004) so a single
fresh USER directive still outranks a machine-set pull.

## THE CLEAR IS FRAGILE — the age bound is not optional

Measured against `coordination_merge._merge_goal` (2026-08-17), the SET and the
CLEAR do not have symmetric durability across boxes:

| operation | cross-box outcome |
|---|---|
| SET, one-sided | **survives**, even when the other side is NEWER (the one-sided-key loop keeps it) |
| CLEAR by removing the key | **RESURRECTED** — the stale side's value is re-added, even when the clearer is strictly newer |
| CLEAR by `null`, clearer strictly newer | cleared |
| CLEAR by `null`, same-or-older `last_modified` | **stale SET survives** (`last_modified` is seconds-resolution, so a same-second tie is reachable) |

Two rules follow, and they are the whole reason this field is safe to ship:

1. **CLEAR by setting `pull_signal: null` — NEVER by removing the key.** Removal
   is resurrected by the merge.
2. **The consumer must not DEPEND on the clear.** `max_age_hours` ages the signal
   out on its own, so a lost clear degrades to "boost expires late" instead of
   "this goal is pinned at rank 1 forever" — which would be strictly worse than
   the starvation the field exists to fix.

`aspirations-update-goal.sh` writes stamp `last_modified` (`cmd_update_goal`), so
a clear through that path is normally the newer write; the age bound covers the
cases where it is not.

**Where the clear lands (g-115-10669).** The consumer's cycle is stamped by the
daemon's `complete-by` (`lastAchievedAt`, `achievedCount`), and that same write
retires a live signal: null, and only when the key is present. Until 2026-10-29 the
only clear was the LAST write of `recurring-close.sh`, after four phases. The
closer's own log for the 2026-09-23 incident shows `lastAchievedAt` 04:19:49 with
the signal still set and the clear at about 04:24:08, so for 4m19s the goal read
"just achieved" and "still pulled" and, because a live signal admits a goal
regardless of schedule, ranked #1 on another box. A signal beside a fresh
`lastAchievedAt` on a checkout older than that change is an in-flight close, not a
lost clear: read the closer's log before diagnosing one. The daemon only picks the
change up after it restarts.

## Producer / consumer

| Field | Written by | Read by |
|-------|-----------|---------|
| `pull_signal` | `core/scripts/pull-signal-set.sh` — the ONE producer, called from three lanes (below) | `goal-selector.py` `apply_pull_boost` (post-scoring pass); CLEARED by the daemon's `complete-by` in the write that stamps the consumer goal's cycle (g-115-10669), and again by `recurring-close.sh` at the end of its close if still set |

Every lane calls the same self-gating script, so a double-fire costs one
`SKIP-live` and nothing else. The decision is the pure function
`pull_signal_producer.decide()` (branch-tested without a daemon, world or git
tree — same shape and same reason as `reducer_self_fence.py::decide`):

| Lane | Call site | Fires when |
|---|---|---|
| WORKER | `iteration-push.sh`, inside the `--push-worker-ref` SUCCESS branch | the carrier push just landed AND `origin/main..HEAD` carries non-merge framework files. Wired at the push rather than in worker-loop's Phase 3.8 prose so it fires on the real event instead of on an LLM remembering a step (guard-403@ayoai-mind), and costs no hot-path bytes |
| REDUCER | `worker-ref-consume.sh --check`, run by the consumer goal or by hand (no close runs it, g-378-18109) | an outstanding TIP carries framework content. `--check` ONLY — a bare `--json` read stays side-effect-free, or diagnosing this instrument would perturb the ranking being diagnosed |
| SWEEP | `completed-not-committed-sweep.py` tier 3 (g-391-55), run by a recurring goal | a finished goal's commit sits only on `refs/workers/**` past the age ceiling, or a drain ran after it without landing it. Covers a body that pushed while running old code, or died before its own producer ran |

The consumer goal id lives in `aspirations.yaml` `pull_boost.carrier_consumer_goal`
(currently `g-306-284`), not hardcoded in any lane.

**Held tips (CARRY).** The REDUCER lane keys its inputs on the outstanding TIP set, so a tip a
reducer is deliberately holding (a placement hold whose owner waits on an external gate)
re-raised the signal, and the STRANDED banner, on every run and on every box until the tip
moved. A hold is recorded once with `worker-ref-consume.sh --carry <ref> --tip <sha>
--owner-goal <g-id> --reason "<why>"` into `world/worker-ref-carries.jsonl`
(`core/scripts/worker_ref_carries.py` owns the schema), and `--check` then prints the tip as
CARRIED and leaves it out of `pull_tip_count` / `pull_first_ref` and out of the STRANDED
thresholds for as long as the ref still points at the recorded SHA. Three properties carry
the design. The key is the tip SHA, so a moved tip voids the hold with no action and a NEW tip
is never masked by an old decision. Every hold expires (`--ttl-h`, default 72h), so a
forgotten one cannot silence the detector for good; the reducer renews a hold it still means.
Every failure direction (lapsed, voided, released, unreadable ledger) leaves the tip counted.
`--carry` requires `--tip` and refuses when the ref has moved past it, so a hold attests to the
commit that was audited. The WORKER lane is unaffected: it stamps on a Body's own push of its
own commits. `--json` carries the producer's inputs (`pull_tip_count`, `pull_first_ref`,
`carried`) so the exclusion can be measured without the side effect `--check` has. A box that
predates this change ignores the ledger, so a held tip keeps re-raising there until it pulls
the framework; nothing else about that box changes.

## Set via

```
# Prefer the producer — it owns idempotence, the age test and the null-clear rule:
bash core/scripts/pull-signal-set.sh --goal <goal-id> --reason "<what landed>"
bash core/scripts/pull-signal-set.sh --goal <goal-id> --clear

# The raw writes it performs (valid only because `pull_signal` is now registered
# in _goal_fields.py — before that both of these were refused):
aspirations-update-goal.sh <goal-id> pull_signal '{"set_at":"2026-08-17T23:00:00","by":"alpha/box-a","reason":"carrier ref, 4 framework files"}'
aspirations-update-goal.sh <goal-id> pull_signal null        # the CLEAR — null, never key removal
```

## Validation

**CORRECTED 2026-08-23 (g-115-6590).** This section previously read "None at the
write layer: `aspirations-update-goal.sh` accepts arbitrary field names today".
That stopped being true the day AFTER this field was documented: g-115-6573
landed `_goal_fields.py::GOAL_KNOWN_FIELDS` on 2026-08-18, and every write of an
unregistered name is now refused by the `goal-field-allowlist` gate.

The consequence was that the documented "Set via" command below **could not
work**, and nothing said so — the consumer had shipped, the convention described
the write, and the field was unwritable. `pull_signal` was missing from the
allowlist for a structural reason worth remembering: that allowlist was derived
from a census of keys OBSERVED on live goals, and a field whose CONSUMER has
shipped but whose PRODUCER has not is carried by no goal, so a census cannot see
it. **Any read-before-write field is invisible to census-derived validation.**
Registering `pull_signal` is part of the change that ships its producer.

Type validation at the write layer is still absent — `parse_value` json-parses a
leading `{` into a dict and otherwise falls through to a string, with no
per-field enforcement. The consumer is defensive instead: a non-dict
`pull_signal`, a missing/unparseable `set_at`, an aged-out signal, or a stamp
more than 1h in the reader's future all yield NO boost and never raise.

## Backward compatibility

Absent on every existing goal, and absence is the no-op path, so selection is
byte-identical for every candidate that carries no signal. `score_goal` emits the
key as `None` when the goal lacks it, so consumers may use `.get()` or `[]`
safely.

## Cross-references

- `core/scripts/goal-selector.py` — `apply_pull_boost`, `load_pull_boost_config`,
  `_PULL_BOOST_DEFAULTS`
- `core/config/aspirations.yaml` — the `pull_boost` block
- `core/scripts/tests/test_goal_selector_pull_boost.py` — 20 pins incl. the
  acceptance bar with the old scorer as positive control
- `guard-1895@ayoai-mind` — size a scorer fix against the NOISE WIDTH, not the deterministic
  deficit
- `guard-3221@ayoai-mind` — a conditional feature must read the artifact the CONSUMER
  receives, not the store the PRODUCER wrote to

# Skip Kind Field (`skip_kind`, g-115-14131)

```json
{
  "goal_id": "g-115-123",
  "status": "skipped",
  "skip_kind": "moot"
}
```

`skip_kind` says why a goal ended `skipped`. It is optional: a goal skipped before the field
existed has none, and none means no statement.

## Why it exists

The cycles detector (`precheck-eval.py cycles`) reads recent skips as failure evidence. Many skips
are not failures (an approved triage, a cleared condition, a duplicate), and the status alone cannot
tell them from an attempt that did not succeed.

## Values (closed set `_goal_fields.SKIP_KINDS`)

| value | meaning | cycles counts it |
|---|---|---|
| `moot` | the premise no longer holds, so there was nothing to do | no |
| `superseded` | other work took this goal's place (also set `superseded_by`) | no |
| `duplicate` | another goal already owns the same work | no |
| `cleared` | the condition the goal reported ended | no |
| `declined` | a decision not to do it, such as an approved triage | no |
| `failed` | attempted and not achieved | yes |

## Writing and clearing

```bash
bash core/scripts/aspirations-update-goal.sh --source <world|agent> <goal-id> skip_kind moot
bash core/scripts/aspirations-update-goal.sh --source <world|agent> <goal-id> status skipped
```

- Both writers (the daemon behind the wrapper, and `aspirations.py`) refuse any other value, and
  goal validation refuses it on a new goal. `skip_kind null` clears it.
- A status write to `skipped` keeps the kind. A status write to anything else clears it, so a goal
  that is reopened and later skipped without a kind counts again.
- Clearing stores `null` and never removes the key: at the next cross-box merge a removed key comes
  back from any peer copy that still holds it.
- A daemon started before this change does not know the field, so recycle it after pulling.

## Reader

`cmd_cycles` drops a skipped goal from its window when its kind is in
`_goal_fields.NON_FAILURE_SKIP_KINDS`, and the window then refills with older closes. A skip with no
kind, with `failed`, or with a value outside the set keeps counting. The compact projection carries
the field (`_COMPACT_GOAL_KEEP`); without that the reader would never see it.

Tests: `core/scripts/tests/test_skip_kind_writers.py`,
`core/scripts/tests/test_precheck_cycles_skip_kind.py`.

# Independent-Read Exclusion Field (`not_by`, g-378-18924)

```json
{
  "goal_id": "g-200-14",
  "title": "Review: the close of g-200-09",
  "intended_agent": "either",
  "not_by": ["agent-a"]
}
```

`not_by` names the agents that may not take a goal. It exists for independent reads,
which are worth exactly their independence: the agent whose work is read must not be
the reader. Optional, and absent on almost every goal.

## Three states

| value | meaning |
|---|---|
| absent or `null` | says nothing about who may take the goal |
| `[]` | nobody is excluded; also silences the text advisory and warning below |
| `["agent-a", ...]` | the named agents may not claim the goal |

## Why it exists

An `either`-routed read whose description asked for a reader other than its author was
claimed by its author (g-378-18924). Until then the only refusal was a tag tied to one
agent: `independent-read` refused the gate's default author (`AUTHOR` in
`core/scripts/gates/independent_read.py`), so a read excluding anyone else, or filed
without the tag, had no structural guard. rb-102662@ayoai-mind records the earlier
workaround, routing the read to a named non-author agent; this field replaces it.

## Readers

- **Claim** (`aspirations-claim.sh`, daemon `claim`): a named agent is refused with
  HTTP 400 `independent_read_refused` and nothing is written. A tag `independent-read`,
  or one ending `-independent-read`, still refuses the default author.
- **Selector** (`goal-selector.py`): the goal is dropped from a named agent's candidates
  and listed in its blocked set with `block_reason: not_my_lane` and `blocker_ref`
  `independent-read:<goal-id>`, so that agent sees it as blocked with a reason, never as
  neither (guard-1698@ayoai-mind). Ranking runs the gate with telemetry off. The selector
  reads full records, so the compact projection does not carry the field.
- **Text warning**: a read goal (title opening `Review:` or `independent read`) with no
  `not_by`, whose title or description names an agent as excluded ("non-agent-a",
  "not by agent-a", "other than agent-a", "neither agent-a"), claims normally. The claim
  response carries the match in `warnings`, and the wrapper prints it on stderr as
  `[aspirations-claim] ADVISORY:`, keeping stdout the goal JSON. Text never refuses: a
  phrase can be conditional ("a non-agent-a read if the diff touches credentials"), and
  a match cannot be told from a mention.

## Writing and clearing

```bash
bash core/scripts/aspirations-update-goal.sh --source world <goal-id> not_by '["agent-a"]'
bash core/scripts/aspirations-update-goal.sh --source world <goal-id> not_by null
```

- Every writer refuses a value that is not a JSON list, an entry that is not an agent
  name (lowercase letters, digits, `-` or `_`), and `either`, which is a routing value.
  The daemon answers 400 `not_by_invalid`; `aspirations.py` prints `REFUSED:` and exits 1.
  On the add path a bare string is refused earlier, as `malformed_structured_value`.
- The daemon's add paths (add-goal, and aspiration add with goals) also refuse a
  `not_by` naming the goal's own `intended_agent` or every active agent, since no agent
  could claim the goal. `aspirations.py`'s goal validation checks the `intended_agent`
  case only. Roster membership is not checked (rb-1700@ayoai-mind): a name this box does
  not know is kept.
- When `intended_agent` is unset and the router would pick an agent that `not_by`
  names, the goal is routed `either` and the add response says so in `warnings`.
- A read goal whose text names an excluded agent while `not_by` is absent gets an
  add-response advisory naming the `not_by` value to set, or `[]` if the exclusion is
  conditional.
- An agent that claimed a read excluding it sets `not_by`, then releases with `--reason-kind other`.
  The daemon does not keep `role` on such a release, because a worker's role release hides a goal
  from every agent's workers (g-306-819): it records `other`, or `locus` under a lane pin, and
  writes no `not_by`.
- The claim gate and the add checks run inside the daemon, so a daemon started before
  this change does not apply them: recycle it after pulling.

Known residual: the update path checks the value's shape only, not the goal's other
fields, so an update can set a `not_by` that names the goal's `intended_agent`. The
agent it is routed to is then refused, and every other agent sees it routed away
(`routed_to_agent`), so it can sit unclaimed. Change one of the two fields.

Tests: `core/scripts/tests/test_independent_read_gate.py`,
`core/scripts/tests/test_goal_selector_independent_read_filter.py`,
`core/scripts/tests/test_not_by_writers.py`,
`core/scripts/tests/test_claim_independent_read_advisory.py`,
`mind_api/tests/test_independent_read_claim.py`.

# Supersession Pointer Field (g-115-7893, 2026-08-27)

```json
{
  "goal_id": "g-364-79",
  "status": "skipped",
  "superseded_by": "g-364-81"
}
```

`superseded_by` names the goal that CARRIES THE WORK this goal was closed in
favour of. Optional; absent on the overwhelming majority of goals.

## Why it exists

Measured 2026-08-26 (~4h of fleet blindness). A duplicate cutover chain
(`g-364-77..80`) was closed `skipped` with the supersession recorded only as
prose in each `outcome_note`. A re-probe sweep read `status == "skipped"` as
NOT-done and re-deferred two goals that had just been unblocked, citing a
premise ("cutover not live") that was already false. Zero vinheim goals were
selectable across 1,400 ranked until a human asked why.

A status-equality check cannot see that the work IS done under a different id.
The behavioural layer (`guard-5185@ayoai-mind`: rewrite dependents in the same pass) asks
the closer to remember; this field lets the probe find out for itself.

## The probe rule

**Never resolve a dependency by comparing `status` to a terminal set.** Use the
shared resolver:

```python
from _dependency_graph import resolve_dependency, supersession_target

verdict, resolved_id, chain = resolve_dependency(target_id, goal_index)
# verdict: "satisfied" | "open" | "unknown" | "cycle"
```

`goal_index` is `{goal_id: goal_dict}`. Four verdicts, and the distinctions are
load-bearing:

| verdict | meaning | correct handling |
|---|---|---|
| `satisfied` | the target, or the goal that superseded it, is `completed` | the gate is met |
| `open` | live, or closed in a way that does not satisfy | still blocked |
| `unknown` | absent from the index entirely | **not** "open" — guard-1890@ayoai-mind: an archived completion is absent too, so absence is ignorance, never evidence |
| `cycle` | the `superseded_by` chain loops | a data defect; repoint it. Undecidable, not unsatisfied |

**`completed` is the ONLY status that satisfies.** Supersession MOVES the
obligation; it does not discharge it. A chain ending in another `skipped` stays
`open` — over-satisfying here would silently green-light a dependency whose
work nobody did, which is strictly worse than the freeze this field fixes.

Chains are followed, so a duplicate-of-a-duplicate resolves to whoever finally
did the work.

## The migration fallback

Rows closed before this field existed (the `g-364-77..80` shape) carry their
supersession only in `outcome_note`. `supersession_target()` reads those, but
**deliberately narrowly**: it requires BOTH a supersession word (`supersed(ed|es|ing)`)
AND a goal id, takes the FIRST id in the note, and only applies to goals whose
status is `skipped` or `superseded`. A note that merely MENTIONS another goal is
not a supersession, and a supersession word with no id resolves to `None` rather
than to a guess.

The explicit field always wins over the note.

## Writing it

The FIELD and the STATUS have deliberately different write paths, and
conflating them is the mistake to avoid.

**The field is writable** (g-115-7893, 2026-08-27):

```bash
bash core/scripts/aspirations-update-goal.sh <goal-id> superseded_by <goal-id>
```

`superseded_by` is a member of `_goal_fields.GOAL_KNOWN_FIELDS`, so
`update-goal` accepts it on any goal in any status. Write it in the same pass
that closes the duplicate — before or after the `status=skipped` write, order
does not matter to the resolver.

**The status is NOT.** `superseded` is a full member of `VALID_GOAL_STATUSES`
but `aspirations.py` refuses a direct `status=superseded` write, routing it
through `complete --intent-satisfied` behind an evidence gate that lists the
goal in `superseded_goal_ids`. That refusal is deliberate and is NOT what the
field fixes: its own message names the sanctioned single-goal route — write the
supersession evidence to `outcome_note`, then set `status=skipped`. The field
makes that route MACHINE-READABLE instead of leaving the pointer in prose.

Prefer the field. The `outcome_note` fallback exists for rows closed before the
field did, and it is a heuristic over prose: it reads only the sentence
carrying the supersession word and skips the goal's own id, which is enough to
resolve 20 of the 32 live pointer-carrying rows and deliberately declines the
rest (measured 2026-08-27 — six of them say "superseded by weeks of later runs",
superseded by TIME, naming no successor at all). A pointer nobody has to guess
at is strictly better than one the resolver has to infer.

## Consumers

- `core/scripts/_dependency_graph.py` — `resolve_dependency` / `supersession_target`
  / `supersession_satisfied_ids` (SSOT, guard-547@ayoai-mind)
- `core/scripts/blocked-signal-resolution-check.py` — precheck 0.5b.12 re-probe path
- `core/scripts/goal-selector.py` — `expand_done_ids_via_supersession`, called at
  all three `global_done_ids` build sites so SELECTION and the `blocked`
  diagnostics resolve done-ness identically
- `core/scripts/_goal_fields.py` — the write-side allowlist
- Tests: `core/scripts/tests/test_dependency_supersession_resolution.py`

**Where it is NOT wired, and why.** `capability-gate.py` is named in this
goal's own outcome text as a dependency probe; it is not one. It and
`gates/capability.py` carry zero references to `blocked_by`, `done_ids` or goal
status — they keyword-match a `failure_reason` against forged skills, SKILL.md
triggers and the capability-routing convention. Wiring supersession there would
be a no-op by construction (measured 2026-08-27). `dependent-unblock.py` IS an
adjacent gap of the same family — when the SUPERSEDING goal completes, the
dependents that name the SUPERSEDED one are never stripped, because that
requires walking the chain BACKWARD — but it is a write path, and the selector
expansion above already prevents the freeze that gap would cause; the residual
defect is a stale `blocked_by` entry, not a blocked goal.

Note `_dependency_graph.TERMINAL_STATUSES` must also list every terminal status,
or `build_graph` keeps a closed goal in the adjacency map and it blocks its
dependents forever — `superseded` and `decomposed` were both missing until
2026-08-27.

---

### Fresh-Session-Only Marker (`requires_fresh_session`)

A boolean goal field that keeps a goal OUT of the candidate pool once the
current session has already closed a goal, and routes it to `blocked[]` with
`block_reason: fresh_session_only` instead. Landed g-115-8482.

**What it is for.** A goal whose terminal step is a MANDATORY destructive
cleanup — terminating a live cloud instance, a bulk archive-then-delete — is
unsafe to *begin* at the tail of a spent context, because losing context
mid-unit orphans the resource. `guard-5683@ayoai-mind` states that as behaviour, and
behaviour alone changed nothing structurally: four agents claimed and declined
`g-368-28` for the same stewardship reason in one day (2026-08-31), and
RELEASING refreshes the scorer's recency terms, so the goal returned at TOP
eight minutes later with a HIGHER score (18.90 → 19.18). Each principled
decline made the next re-offer stronger, and every claimant paid a full re-read
first. This marker is the structural half.

**Field**

```yaml
requires_fresh_session: true      # withheld once this session has closed a goal
                                  # absent / false — no effect whatsoever
```

**Why not a `defer_reason`.** A defer re-probes on a cadence and fail-opens on
a clock. That is right for a premise which is a WORLD condition ("is the
service up yet?") and wrong here: nothing will ever become true. The
discriminator, from the goal's own field evidence — *is there a world-state
change that would make this goal safe? If yes it is a defer; if the only thing
that must change is WHO IS LOOKING AT IT and WHEN, it is this marker.*
`g-115-5735` demonstrated the failure from the other end: it HAD the nearest
available suppressor (`deferred_until`) and the re-offer re-armed the moment
that clock lapsed.

**Selector behavior.** `goal-selector.py::_requires_fresh_session` is called
from BOTH `collect_candidates` and `collect_blocked`, immediately before each
`defer_reason` arm — outside it, deliberately. The marker test short-circuits,
so an unmarked goal never reaches the session probe and ranking is unchanged.
**SYMMETRY (g-115-3150): the two call sites must stay logical complements.** A
suppressor wired into only one makes the goal fall out of BOTH lists — not a
candidate there, not blocked here. Pinned by
`core/scripts/tests/test_goal_selector_fresh_session_marker.py`, whose
`test_marked_goal_is_in_exactly_one_list` fails on either one-site mutation.

**Session signal, and its one known hole.** "Has this session closed a goal?"
reads the IN-SESSION `goals_completed_this_session` working-memory list (never
`load_recent_class_completions()`, which is a cross-session window and would
suppress forever). The property that actually matters is REMAINING CONTEXT, not
goals closed — so a long session that has closed nothing is still context-spent
and will still be offered a marked goal. That gap is documented rather than
papered over: the available context sensor is not trustworthy (it read `fresh`
with 479,998 tokens of headroom through a measured exhaustion, 2026-09-04), and
a suppressor keyed on a lying sensor is worse than one keyed on an honest proxy
whose limits are written down.

**Set via**

```
bash core/scripts/aspirations-update-goal.sh --source world <goal-id> requires_fresh_session true
```

Registered in `core/scripts/_goal_fields.py::GOAL_KNOWN_FIELDS` — without that
registration the update endpoint refuses the field and the suppressor is
shipped-but-unreachable.

**Backward compatibility.** Optional, default absent. Every goal without the
marker collects, ranks and blocks exactly as before.


## `protect_class` (g-115-16729, Runway Plan v4 step 4)

An optional string naming the protected class a goal belongs to (e.g. a money path, a cash saver, `ambiguous`).
Absent or blank means unprotected. Registered in `GOAL_KNOWN_FIELDS`; written with
`aspirations-update-goal.sh --source world <goal-id> protect_class <class>`.

- **Selector**: `goal-selector.py` emits the sparse row key `protect_class` (non-blank string only) and
  `apply_protect_floor` lifts every claimable, executable tagged row to at least the `pool_percentile`-th score
  (default 0.75) of the untagged rows. Boost-only; untagged rows and rows already above the floor are unchanged.
  A lifted row records `breakdown.protect_floor` and `raw.protect_floor_pre_score`.
- **Config**: block `protect_floor` (`enabled`, `pool_percentile`) in `core/config/aspirations.yaml`; the
  loader falls back to the same defaults. `enabled: false` makes the pass inert.
- **Close refusal** (`gates/protected_close.py`): a status write of skipped, superseded or expired on a tagged goal is refused (`protected_goal_close_refused`) unless the writer's session is the goal's own `claimed_by_sid` / `executed_by_sid`. It runs in the daemon (`aspirations_write.py` Layer 0d), the CLI twin (`aspirations.py`, which carries no session, so it always refuses) and `groom-verdict` close-moot / merge / rb-route (before the re-home). `completed` and `blocked` are not refused. The only way out is clearing or changing `protect_class`, a visible write of its own.
- **Tests**: `core/scripts/tests/test_goal_selector_protect_floor.py`, `mind_api/tests/test_protected_close_gate.py`, the protect cases in `core/scripts/tests/test_groom.py`.
