# Iteration Close Digest — LLM Residue

Companion to `core/scripts/iteration-close.sh`. That script handles the
mechanical bookkeeping (status updates, streaks, journal index, WM appends,
team-state, diary, board posts, utilization feedback). This digest covers
what ONLY the LLM can do — the judgment calls that required full SKILL.md
context in the old pipeline.

Read this once per session. Reference it at each of the three orchestrator phases.

---

## § VERIFY (Phase 5 — after `iteration-close.sh --phase verify`)

**Always:**

1. **Q1 EVIDENCE** — Name one concrete artifact that would exist only if the
   goal succeeded. Verify it (Read, Grep, command output). If absent: goal is
   NOT verified; status stays `blocked` or `in-progress`.

1.5. **Q1.5 GENERATED CHECKLIST** (TICKing All the Boxes, 2410.03608 — BRD
   Gap 15) — when Q1 passed, generate a 5–10 item yes/no checklist from the
   goal's title/desc/action and evaluate each against the artifact. A failure of
   an item the goal's OWN `verification.outcomes`/`checks` declared = a real miss
   → fail Q1 (conservative gate). A failure of an item the goal's criteria did
   NOT cover is logged to `meta/missing-verification-criteria.jsonl` (a
   goal-template signal, not a current-goal failure); `q15-record.sh` does
   the split, gate and writes. Skipped when `outcome_class == routine` or
   `zone == tight`. Full protocol: aspirations-verify SKILL.md § Q1.5.

2. **Q2 NEGATIVE CHECK** — Name the most likely failure mode. Check for it.
   If the goal made a negative claim (e.g., "field X is missing"): run
   `zero-count-gate.py` / `audit-schema-gate.py` / `exhaustive-search-gate.py`
   as applicable. The gates are mechanical; the *claim extraction* is yours.

3. **Q3 INTEGRATION SCOPE** — Unit-only or integration? If integration, spot-check
   at least one call site beyond the immediate change.

4. **Closure note** (g-375-05). For a `completed` close it opens with the evidence
   table, one row per verification outcome, then the factual result for handoff
   and journal:
       OUTCOME <n>: MET — <measured value>. Source: <command + output | path | sha | the two timestamps>
       OUTCOME <n>: NOT MET — <what is missing>; deferred to <goal-id>
   Write it to a file and pass `--summary-file <file>`. do_verify's closure-evidence
   gate refuses a completed close without the table, or whose MET row cites a
   missing path or store key, or an interval without two timestamps, or whose NOT
   MET row names no live (pending or in-progress) carrier. If the record already
   carries an outcome_note, the gate reads THAT note, not the file (guard-4246):
   append the rows BEFORE the first attempt (`goal-field-append.sh --source <src>
   <goal> outcome_note <marker> --value-file <rows>`); when the domain suite would
   run, this gate refuses before it starts (g-115-13103).
   The refusal prints the fix: append a `(corrected)` row per failing outcome, then
   re-run the same close. `--outcome-note-file <file>`
   rewrites the whole note instead: it REPLACES it, so put the rows above its text.
   Spec: goal-schemas.md § Closure Evidence Table. Blocked/skipped closes take a
   one-line `--summary`. A unit that did not finish, on a goal that stays valid,
   closes `--status released` with its measurement as `--summary` (appended to
   outcome_note; the first line is the release reason). That close releases the
   claim itself: run no `aspirations-release.sh`, state-update or learning-gate
   after it (g-115-4113). A worker hands the same file to the close as
   `--narrative-file`; the status write lands it (g-374-495).

5. **Gate D primary-outcome env (only when `gate-d-check.sh` returns "on";
   GATE-INTEGRITY — omni-blessed text, do not modify):** prefix the
   iteration-close/recurring-close call with `GATE_D_VERIFY_FIRST_PASS=<true|false>
   GATE_D_VERIFY_ESCALATION_DEPTH=<0-3> GATE_D_RETRY_COUNT=<n>`. first_pass=true
   ONLY if Q1-Q3 accepted on the FIRST attempt with no re-execution AND the final
   status is `completed`. **`blocked`/`skipped` goals are first_pass=false, always**
   (amendment 6 — compute from what happened; never default to true). Arm-blind:
   never name or infer the experiment arm.

**On failure:** write the failure summary (one sentence, specific) and pass
it via `--summary` so the diary captures it.

---

## § STATE-UPDATE (Phase 8 — after `iteration-close.sh --phase state-update`)

**Quality flags at invocation time** (deep outcomes only — restores
`improvement-velocity.yaml` signal that was dead-zero across 206/206 goals
through week 17; rb-428 twin, g-115-228). When invoking
`iteration-close.sh --phase state-update`, populate from this iteration's
in-turn tool history:

- `--tree-updated` (boolean flag, no value) — present iff this iteration
  Edit'd a tree node `.md` under `world/knowledge/tree/` OR `_tree.yaml`.
- `--artifacts-count <n>` — count of artifact-creating script calls in
  this iteration (`reasoning-bank-add.sh`, `guardrails-add.sh`,
  `experience-add.sh`, `pattern-signatures-add.sh`, `tree-add-child-node.sh` for new
  nodes). Saturates at 5 in `compute_learning_value` — passing a higher
  number is harmless but no extra credit.
- `--encoding-score <0.0–1.0>` — pre-curator estimate of insight richness
  (Step 3 curator gate gives the authoritative score AFTER this call, but
  the velocity calc fires inside the bash call). Use 0.3 baseline; 0.7+
  when the iteration produced distinct findings with concrete values
  (numbers, file paths, thresholds, error codes); 0.0 for ritual outcomes
  with no encoding work.
- `--findings-count <n>` — distinct findings/observations from execution
  (1 finding ≈ "I noticed X" with one concrete claim). Saturates at 4.

Absent flags fall back to argparse defaults (`tree_updated=false`,
`artifacts_count=0`, `encoding_score=0.0`, `findings_count=0`) which produces
`learning_value=0.0` — i.e., legacy callers that don't pass quality flags
keep the pre-fix behavior, no regression.

**Routine outcomes:** nothing below — including the quality flags. The
script's outcome-class dispatch short-circuits `run-all` on routine, so the
flags are never read.

**Deep outcomes only** — perform in order:

1. **Precision extraction (Step 8a)** — scan the execution trace for exact
   values: numbers, file paths with line numbers, error codes, thresholds,
   commit hashes, config values. Build a precision manifest: items of shape
   `{label, value, unit, context}`. When in doubt, INCLUDE.

2. **Key Insights composition (Step 8c)** — 1–3 sentences of qualitative
   insight for the target tree node's "Key Insights" section. Find the node
   from state-update's `NODE (Step 8c` line (`node <key> <file>`: its `file`;
   `no-node`/`no-category`: `conventions/category-registry.md`, "The node a step
   works on"; `not resolved`, or no line: `category-resolve.sh --label
   "<goal.category>"`). This is the core LLM-irreducible step.

3. **Curator gate (Step c.5)** — score the insight 0–1 on three dimensions:
   - **Coverage**: does it add info not already in the node? (vague/reinforcing → 0.2; concrete new info → 0.8+)
   - **Specificity**: can I state a concrete fact/threshold/procedure? (exact values → 0.8+; vague feelings → 0.2)
   - **Actionability**: what specific action does it tell me to take? ("be careful" → 0.1; "check X before Y" → 0.8)

   Then `curator-gate.sh` (scores, goal title and category, node, insight) applies the
   weights and threshold from `memory-pipeline.yaml` `curator_gate` and, on a reject,
   APPENDS the insight through `overflow-queue-append.py` to `agents/<agent>/session/overflow-queue.yaml` (the store
   consolidation's Overflow Queue Management reads). On a reject DO NOT write to tree.
   On a pass: write Verified Values + Key Insights to the node via Edit. The T21 PostToolUse hook auto-bumps `last_updated` on the node — no explicit `tree-update.sh --set` call required (guard-531; see encoding-protocol-digest.md §6).

4. **Decision rules (Step 8e)** — bash-enforced via
   `decision-rules-append.sh` (see `phase-bash-enforcement-digest.md` §
   PHASE 8e for the full LLM residue). If a clear IF-THEN emerged,
   pipe `{"if":"...","then":"..."}` to the wrapper; if no rule, pipe
   empty stdin (the wrapper emits `reason=no_rule_passed` for
   aggregate drift detection). Format, dedup (>=70% token overlap),
   and section insertion are all handled by the wrapper.

5. **Consistency scan (Step 8f)** — if the insight changes a factual claim
   already in the node (count, threshold, formula, status), search the rest
   of the node for stale references. Use Edit `replace_all` for unambiguous
   strings; case-by-case for ambiguous ones.

6. **Execution feedback (Step 8.11)** — rate this goal's spec on 3 dimensions (0–1):
   clarity, scope_accuracy, verification_quality. Append to `meta/step-attribution.yaml`
   or equivalent if a score is particularly high/low. Low scores signal goal-spec
   work for the next iteration.

7. **Fresh-eyes dispatch (Step 8.78 — deep outcomes only)** — `iteration-close.sh
   do_state_update` runs `post-state-update-gate.sh deep` and, when it fires,
   writes the full gate JSON (plus a `set_at` stamp) to WM slot
   `fresh_eyes_dispatch_pending` AND prints
   a `[iteration-close] DISPATCH: /fresh-eyes-code required` line to stderr.
   When you see that line in this iteration's output (or when
   `wm-read.sh fresh_eyes_dispatch_pending` returns non-null), invoke
   `/fresh-eyes-code` with the file list from the JSON. After review completes,
   stamp the dispatch timestamp then clear the signal, in one call:
   `sentinel-dispatch-close.sh --slot fresh_eyes_dispatch_pending` (stamps
   `fresh_eyes_last_dispatch` first, then clears). Stamp on ANY clear,
   dispatch or justified-no-dispatch. Why the stamp is load-bearing and the
   dispatch stays LLM-only:
   `core/config/rationale/iteration-close-digest-notes.md` § Item 7.

8. **Outcome-observation hook (deep outcomes only — bash-only, no LLM action)** —
   no residue. What it runs:
   `core/config/rationale/iteration-close-digest-notes.md` § Item 8.

### Slow-filesystem backgrounding (deep outcomes) - do NOT wait, do NOT `timeout`

On deep outcomes, `iteration-close.sh --phase state-update` runs
`iteration-commit.sh` (git add/commit, push if configured) in PROJECT_ROOT. On
slow-filesystem deployments (a cloud-synced or network-mounted working tree, or
a large repo) that commit can take long enough that the Bash tool BACKGROUNDS the whole
state-update call. When it does:

1. **Do NOT wait for it.** Proceed IMMEDIATELY to the learning-gate phase (then
   productivity-check). The script writes the loop-state-bump
   (`loop-state-bump-counters.py` -> `goals_completed`/`productive_goals` in WM)
   EARLY, before the slow git tail - so the counters are already durable by the
   time you reach learning-gate; the git commit finishes async and is confirmed
   by the background-task completion notification. An idle turn-ending wait here
   is exactly what lets the Stop hook fire mid-close and ORPHAN learning-gate +
   productivity-check (the close tail never runs; the loop can stall).

2. **NEVER wrap the state-update call in `timeout`.** A `timeout` firing
   mid-commit kills the git op half-done - `goals_completed` unbumped, files
   uncommitted - which then has to be reconciled the next iteration.

Same applies to `recurring-close.sh` deep closes (same commit path). The
2026-06-07 incident and validation:
`core/config/rationale/iteration-close-digest-notes.md` § Slow filesystem.

The same holds for `--phase verify` when it prints `[domain-suite-gate] ... Expect up to
25 min ... It is not hung`: launch it with `run_in_background` and NO `timeout`, and
read its log for the `EXIT=` line. The gate's window opens at the earlier of the goal's
`started` and `claimed_at`, so a REOPENED goal owes the domain suite for files its first
claim wrote. Measured 2026-12-09 (g-385-03): `timeout 540` killed the close mid-suite
("Terminated", the status write never ran); the re-run went to the background.

---

## § LEARNING-GATE (Phase 12 — after `iteration-close.sh --phase learning-gate`)

**All outcomes:**

1. **Meta-learning signal** — ONE question: "Did the way I learned from this
   goal suggest a better procedure?" If yes: append to `meta/meta-log.jsonl`
   via `meta-log-append.sh` with event=meta_signal.

2. **Forced-encoding catch (deep outcomes)** — on a curator-gate reject:
   `encoding-force-pick.sh gate --goal {goal.id} --category "{goal.category}"`. `force`:
   `top.observation` into `node.file`'s Key Insights (null `node`: `node_reason`, then
   Step 8c). `deferred`, `none`, `error` (nothing was read): no write.

3. **Unreflected hypotheses** — if iteration-close.sh reported `LLM-ACTION: N
   unreflected hypotheses`, invoke `/review-hypotheses --learn`.

4. **Cadence** — act on learning-gate's `cadence:` line, which ran the checks and the
   curation scan: periodic reflection DUE → the 5 reflection questions (patterns /
   surprises / stale nodes / conclusion audit / encoding frequency), findings to
   sensory_buffer; full-cycle fire → `/review-hypotheses --learn` + `/reflect --full-cycle`.
   Curation counts are advisory (guard-707). UNREADABLE/UNKNOWN/FAILED: check by hand.

5. **Experience archival (deep outcomes only — Phase 4.25)** — the retroactive
   safety net: if Phase 4.25 was skipped entirely, `experience-staleness-check.sh`
   (default 12h threshold) fires at productivity-check time, and you compose the
   record here instead (`experience-archive-goal.sh`; residue:
   `phase-bash-enforcement-digest.md` § PHASE 4.25). The check writes the
   `force_experience_archival` WM sentinel, and Precheck Phase 0-pre2 blocks goal
   selection until the missed record is composed. History:
   `core/config/rationale/iteration-close-digest-notes.md` § Item 5.

---

## After learning-gate

Run `iteration-close.sh --phase productivity-check`. This invokes the
productivity stop gate (`productivity-stop-gate.sh`). If the gate triggers,
`stop-requested` is set and the orchestrator's Phase -1.4 handles graceful
shutdown on next loop entry. Parameters: `core/config/aspirations.yaml` →
`productivity_gate`.

**Then `LOOP_CONTINUE`** — re-invoke `Skill('aspirations') with args='loop'`
(no `loop_state` write). Text-only output at this point kills the session.
