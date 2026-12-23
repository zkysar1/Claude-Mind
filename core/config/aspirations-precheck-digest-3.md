# Aspirations-Precheck Digest, part 3 — lanes the entry battery runs: their bodies

Third of three parts (part 1, `aspirations-precheck-digest.md`, says why it
is split). Loaded by `bash core/scripts/load-precheck-digest.sh 3`.

Moved here from the SKILL.md (research item 46): the always-run and medium lanes that `iteration-open.sh` dispatches before the skill loads, and the seven sentinel-consumer phases that `precheck-sentinel-battery.sh` reports. The skill loads for its residue (the partner snapshot, the Phase 0 hygiene, the aspiration-health write and the rest), so these bodies rode along unread on every load. Each phase keeps its header, its meter check and its drop line inline; the cadence battery (0.5e) and the completed-not-closed drain (0.5g.7) stay inline too.

## Phase 0-pre: Tree-Debt Critical Gate (g-115-81, source-dispatch g-115-721)

Runs BEFORE Phase 0 completion checks. Consumes the `force_tree_maintain` WM
signal set by:
  - iteration-close.sh learning-gate when tree debt exceeds
    `tree_debt_check.debt_threshold * 3` (default 60). Heavy: invoke
    /tree maintain --backlog.
  - tree-encoding-drift-gate.py dual-write (g-115-700) when encoding-drift
    threshold crossed (default 3). Lightweight: drift acknowledged via
    log-and-clear; no /tree maintain invocation. Without source-based
    dispatch, encoding-drift fires /tree maintain --backlog every 3 closes
    regardless of actual tree-debt (witnessed iter-19/21/23 of bravo session,
    backlog 145 stays static, 0-action passes accumulate). g-115-721 fix.

Prevents the LLM-abbreviation drift that grew backlog 85→151 over sessions
48-50 — the obligation is now bash-emitted and mandatory, not an advisory
INFO line that gets skipped under context pressure.

```
signal = Phase 0-pre.0d battery payload for force_tree_maintain
         (fallback only if battery errored: Bash: wm-read.sh force_tree_maintain --json)
IF signal is not null:
    source = signal.get("source", "tree-debt-critical")
    IF source == "encoding-drift":
        Output: "▸ TREE-ENCODING-DRIFT GATE: force_tree_maintain source=encoding-drift threshold={threshold} — drift acknowledged, no /tree maintain invocation (lightweight path, g-115-721)"
        # No /tree maintain. The encoding work was supposed to fire via
        # aspirations-state-update Step 8 force_tree_encoding consumer but
        # the routing path bypassed it. The dual-write (g-115-700) was meant
        # as a backstop but /tree maintain --backlog is the wrong action for
        # encoding-drift (it does decompose/distill backlog drain, not
        # missing-encoding catch-up). Acknowledging the drift via clear-only
        # path lets the agent continue without 0-action heavy maintenance.
        # When tree-debt actually becomes critical (debt > threshold * 3 = 60),
        # iteration-close.sh learning-gate writes the signal with
        # source=tree-debt-critical (or missing), routing to the heavy path.
    ELSE:
        # source=tree-debt-critical or missing (legacy/learning-gate path)
        Output: "▸ TREE-DEBT GATE: force_tree_maintain set (source={source}, count > threshold)"
        invoke /tree maintain --backlog
    # Stamp consumer-dispatch timestamp BEFORE clearing — consumption-aware canary
    # requires this; stamp FIRST so interrupts leave the safe direction.
    # Rationale (WHY consumption-aware stamp): core/config/rationale/precheck-gates.md
    # Then clear (one-shot; the drift gate or learning-gate re-sets if still indicated)
    # through verified-wm-set.sh (read-back, retry once, loud; g-115-3698), as every
    # clear in this file. sentinel-dispatch-close.sh does both, stamp FIRST:
    # wm-set.sh force_tree_maintain_last_dispatch, then verified-wm-set.sh force_tree_maintain.
    # Rationale (WHY every sentinel clear is read back): core/config/rationale/aspirations-precheck-phase-notes.md § 0-pre verified clears
    Bash: sentinel-dispatch-close.sh --slot force_tree_maintain
    # Continue to Phase 0 (compact data may now be stale — Phase 0.5 re-reads it).
```

## Phase 0-pre2: Experience Archival Gate (rb-428)

Runs AFTER tree-debt gate, BEFORE Phase 0 completion checks. Consumes the
`force_experience_archival` WM signal set by `experience-staleness-check.sh`
when `experience.jsonl` is stale beyond the configured threshold (default 12h,
tunable via `EXPERIENCE_STALENESS_HOURS` or `experience_archival_gate.staleness_hours`
in `core/config/aspirations.yaml`). Forces the LLM to compose and submit the
missed experience record before goal selection proceeds. Prevents the 30–76h
drift that g-248-07 surfaced — the bash canary (g-248-16) detects it, this
gate forces action.

Pattern mirrors the tree-debt gate above verbatim — wm-read → if non-null →
action → wm-set 'null'. One-shot retry: if composition fails, the sentinel
persists and the gate fires again next iteration until the LLM succeeds.

```
signal = Phase 0-pre.0d battery payload for force_experience_archival
         (fallback only if battery errored: Bash: wm-read.sh force_experience_archival)
IF signal is not null:
    Output: "▸ EXPERIENCE-ARCHIVAL GATE: force_experience_archival set (last entry {last_entry_id}, {age_hours}h stale)"
    # Compose the missed experience record per Phase 4.25 instructions
    # (execute-protocol-digest.md §4.25). Use the most-recent deep goal's
    # context reconstructible from:
    #   - working memory: wm-read.sh goals_completed_this_session
    #   - prior iteration's journal entry: agents/<agent>/journal/YYYY/MM/YYYY-MM-DD.md
    #   - retrieval-session.json (tree_nodes_loaded)
    # If no deep goal is reconstructible (e.g., routine-only streak), write a
    # minimal placeholder record with a short `note` explaining the gap, AND
    # clear the sentinel — do not loop.
    # FORCED-FLIP GUARD (g-xw-20260717T220413-01): a "deep" close whose
    # last_outcome_origin is forced (Block C anti-drift streak flip) carries
    # ROUTINE content — its deep label is streak mechanics, not substance.
    # Treat forced-flip closes like routine for THIS gate: if every deep close
    # since the last experience entry was a forced flip, do NOT compose a full
    # experience record from its routine content (that manufactures a
    # contentless filler entry). Take the placeholder path instead (note:
    # "window contained only forced-flip deep closes — no genuine deep content
    # to archive") and clear the sentinel. Genuineness check: the goal record's
    # last_outcome_origin field ("genuine" vs "forced"), or the close output's
    # outcome_in=routine/outcome_out=deep line.
    <compose experience-add.sh JSON payload>
    # WRITE + CLEAR AS ONE GUARDED STEP (g-115-4177). Do NOT hand-compose
    # `experience-add.sh ... ; wm-set.sh <slot>` — that shape is the defect, and
    # `&&` does not fix it: experience-add.sh can exit **rc=0 while REFUSING the
    # payload**, so exit status is not proof the record landed. The primitive owns
    # the read-back: it runs the write, re-reads it, and clears ONLY if BOTH pass;
    # on any failure it leaves the sentinel SET with a diagnostic naming which
    # check failed, so the obligation re-surfaces next iteration (fail-CLOSED).
    # The clear is issued as its own invocation, never sharing a Bash call with
    # the write it gates (guard-1870).
    # `.raw`, NOT `.json` — the extension is the bulk-junk marker (temp-store.md);
    # a bare `.json` here is prohibited (guard-1101 / guard-1034 / guard-3260).
    # Rationale (WHY hand-composed write+clear lands nothing; .json payloads pile up): core/config/rationale/aspirations-precheck-phase-notes.md § 0-pre2 guarded write-and-clear
    Bash: printf '%s' '<payload-json>' > agents/<agent>/temp/exp-payload.raw
    Bash: bash core/scripts/sentinel-clear-guarded.sh \
            --slot force_experience_archival \
            --verify "bash core/scripts/experience-read.sh --id <experience_id>" \
            --expect "<experience_id>" \
            -- bash -c 'bash core/scripts/experience-add.sh < agents/<agent>/temp/exp-payload.raw'
    # rc=0 cleared · rc=1 the write failed · rc=2 the write did not land (read-back
    # empty or id mismatch) · rc=3 usage/clear error. On 1 or 2 do NOT narrate
    # "experience archived" — read the diagnostic, fix the payload; the sentinel
    # re-fires.
    # Continue to Phase 0.
```

The gate does NOT write `stop-requested` or `stop-loop` — it blocks goal
selection via the precheck pattern (LLM sees sentinel, acts, clears it) rather
than terminating the loop.

## Phase 0-pre2.5: Evolution-Stub Finalize Gate (g-115-2180, rb-428 family)

Runs AFTER the experience-archival gate, BEFORE the fresh-eyes-code gate.
Consumes the `force_evolution_finalize` WM sentinel set by
`evolution-stub-pending-check.sh` (wired into `iteration-close.sh`'s
productivity-check maintenance tick, beside `evolution-stub-expiry.py`).

**Why this gate exists.** `evolution-record.py` writes an `awaiting_completion`
stub on every `self.md` / `program.md` edit. The LLM is then supposed to call
`evolution-complete.sh`, which records the WHY and — for a MATERIAL `agent_self`
change — fires the **guard-380 user notification**. *Nothing ever prompted that
call.* This gate is the missing PROMPT; the expiry sweep remains the honest fallback.
Rationale (WHY 11 of 65 material Self edits reached the user): core/config/rationale/aspirations-precheck-phase-notes.md § 0-pre2.5 evolution-stub gate

Every sibling obligation in the rb-428 family (tree-debt 0-pre, experience-archival
0-pre2, fresh-eyes-code 0-pre3, metric-encoding 0-pre4) already had a forcing
consumer. Self-evolution finalization was the one that did not.

Pattern mirrors Phase 0-pre2 verbatim — wm-read → if non-null → action → clear.
One-shot with retry: the producer re-fires the sentinel every iteration until the
stub is finalized, so a failed completion is never lost.

```
signal = Phase 0-pre.0d battery payload for force_evolution_finalize
         (fallback only if battery errored: Bash: wm-read.sh force_evolution_finalize --json)
IF signal is not null AND signal.count > 0:
    Output: "▸ EVOLUTION-FINALIZE GATE: {signal.count} awaiting_completion stub(s) ({signal.material_count} MATERIAL) past {signal.threshold_minutes}min — finalizing before goal selection"
    FOR EACH stub in signal.stubs:
        # Reconstruct the WHY from the session's own record — the journal entry,
        # the goal that motivated the edit, the .history snapshot named in the
        # stub, or the diff_excerpt carried on the stub itself.
        #
        # NEVER FABRICATE. If the rationale genuinely cannot be reconstructed
        # (e.g. the edit was made by a prior session whose context is gone), do
        # NOT invent one — leave the stub and let evolution-stub-expiry.py record
        # `expired` honestly at 24h. A fabricated reasoning string is worse than
        # an absent one (verify-before-assuming.md; and it is exactly what the
        # expiry script's docstring refuses to do). Log the skip and move on.
        Bash: bash core/scripts/evolution-complete.sh \
                --revision-id {stub.revision_id} \
                --reasoning "<>=80-char rationale, reconstructed from real evidence>" \
                --signal-source {sq-012 | fresh-eyes-review | user-directive | ...} \
                --signal-evidence '[{"type":"goal","id":"<goal-id>"}, ...]'
        # For change_class=material + file_kind=agent_self, evolution-complete's
        # Phase 5 AUTO-posts the decisions board AND AUTO-emails the user
        # (guard-380). No manual notification call is needed here.
    # Stamp consumer-dispatch timestamp BEFORE clearing — this sentinel is
    # CONSUMPTION-AWARE in the canary (g-115-3678). Its producer re-arms every
    # iteration while any stub is pending, so a bare presence-count would fire
    # on the legitimate never-fabricate path above (a stub left for the 24h
    # expiry). The canary's discriminator is dispatch ADVANCEMENT, so stamp on
    # ANY handling — finalized, OR a justified skip because the rationale was
    # genuinely unreconstructable. Stamp FIRST so an interrupt leaves the safe
    # direction. (Mirrors Phase 0-pre / 0-pre3 / 0-pre4.)
    # Then clear. If a completion failed, the producer re-sets the sentinel next
    # iteration — do not hand-retry in a loop here. One call, stamp FIRST:
    Bash: sentinel-dispatch-close.sh --slot force_evolution_finalize
    # Continue to Phase 0-pre3.
```

The gate does NOT write `stop-requested` or `stop-loop` — same precheck pattern
as its siblings. Reversibility: raise `--threshold-minutes` in `iteration-close.sh`
to an unreachable value (or remove the one-line call) to stop sentinel writes
without touching this consumer.

**Scope note.** The producer covers the `self` + `program` streams ONLY — the two
carrying the guard-380 promise. It deliberately does NOT cover script/skill/rule:
`script-evolution.jsonl` measured 152 pending / 1992 expired vs 23 final (a **99%
expiry rate**) on 2026-07-14, so widening the gate there would fire every iteration
forever and train the agent to ignore the sentinel. That backlog is a separate
finding with its own goal.

## Phase 0-pre3: Fresh-Eyes-Code Dispatch Gate (g-115-281)

Runs AFTER experience-archival gate, BEFORE Phase 0 completion checks. Consumes
the `fresh_eyes_dispatch_pending` WM signal set by `iteration-close.sh
do_state_update` when `post-state-update-gate.sh` fires (default thresholds:
≥3 core files changed OR ≥150 LOC OR new script under `core/scripts/`).
Forces /fresh-eyes-code dispatch before goal selection so the deferred review
backlog cannot accumulate across iterations the way it did before this gate
existed (33 core files / 605 LOC silently buffered when no consumer was wired).

Pattern mirrors Phase 0-pre and Phase 0-pre2 — wm-read → if non-null → action →
stamp `fresh_eyes_last_dispatch` → **emit the dispatch-observation firing** →
wm-set 'null'. It is no longer verbatim: this phase alone carries the extra
telemetry step (g-115-5323), because this sentinel is the only one whose payload
can MERGE, and `merged_payloads` had no durable store to reach. The signal payload is
the full gate JSON
(`{"fired":true,"core_count":N,"loc_changed":N,"reason":"...","files":[...],"set_at":"..."}`),
so the dispatcher has the file list + reason without re-running the gate.
Rationale (WHY fresh_eyes_last_dispatch stamp): `core/config/rationale/precheck-gates.md`

```
signal = Phase 0-pre.0d battery payload for fresh_eyes_dispatch_pending
         (battery omits fired!=true payloads — a printed line IS actionable;
          fallback only if battery errored: Bash: wm-read.sh fresh_eyes_dispatch_pending --json)
IF signal is not null AND signal.fired == true:
    Output: "▸ FRESH-EYES-CODE GATE: fresh_eyes_dispatch_pending set ({signal.core_count} core files, {signal.loc_changed} LOC, reason={signal.reason}) — invoking /fresh-eyes-code before goal selection"
    invoke /fresh-eyes-code with files = signal.files
    # EPHEMERAL TARGET — sanctioned non-dispatch branch: this sentinel snapshots a
    # PATH, not content. VALIDATE with `ls` first; if none exists, publish the
    # `informs` finding naming the absent target (that post IS the record) and fall
    # through to the stamp/gate-log/clear below — never leave it set, never force
    # the skill onto a proven-absent target. Sibling of 0-pre4's guard-655 clause;
    # measured trace: `core/config/rationale/precheck-gates.md` § Ephemeral fresh-eyes target.
    # Stamp consumer-dispatch timestamp BEFORE clearing — canary requires advancing
    # timestamp to detect bypass vs. keeping-up. Stamp FIRST for interrupt safety.
    # Rationale (WHY fresh_eyes_last_dispatch stamp): core/config/rationale/precheck-gates.md
    # (g-115-5323) Durable, cross-agent record of THIS dispatch.
    # merged_payloads absent or 1 = unmerged; >=2 = merged (fresh-eyes-sentinel-merge.py).
    # Pass null when the key is absent — absence IS the unmerged reading, and the
    # sample needs it as the baseline, so do not omit the row for lack of a value.
    # EMITTED BEFORE THE CLEAR on purpose: an interrupt after this line costs one
    # duplicate row, which is self-describing and harmless.
    # Rationale (WHY merged_payloads reached no durable store): core/config/rationale/aspirations-precheck-phase-notes.md § 0-pre3 dispatch record
    # One call: stamp fresh_eyes_last_dispatch, log fresh-eyes-dispatch-observation
    # (trigger = signal.reason; merged_payloads/core_count/loc_changed from the
    # payload, null when absent), then verified-wm-set.sh fresh_eyes_dispatch_pending.
    Bash: sentinel-dispatch-close.sh --slot fresh_eyes_dispatch_pending \
        --observe fresh-eyes-dispatch-observation \
        --caller "aspirations-precheck/SKILL.md:Phase 0-pre3" \
        --extra-keys merged_payloads,core_count,loc_changed
    # Continue to Phase 0.
```

The gate does NOT write `stop-requested` or `stop-loop` — same precheck pattern
as Phase 0-pre and Phase 0-pre2. Reversibility: post-state-update-gate.sh has
its own cooldown logic (compares current file set against last-fire snapshot in
WM); flipping its threshold envs (`CORE_FILE_THRESHOLD`, `LOC_THRESHOLD`) to
unreachable values stops sentinel writes without touching this consumer.

## Phase 0-pre4: Metric-Encoding Dispatch Gate (g-115-724, rb-917)

Runs AFTER fresh-eyes-code dispatch gate, BEFORE Phase 0 completion checks.
Consumes the `force_metric_encoding_pending` WM signal set by
`iteration-close.sh do_state_update` when `post-state-update-metric-gate.sh`
fires on deep-outcome closures. Content-gate sibling to the rb-428 counter-gate
family (tree-debt, experience-archival, fresh-eyes-code, tree-encoding-drift)
— catches "LLM did the encoding step on the wrong content" rather than
"LLM skipped the encoding step entirely."

Rationale (WHY metric-encoding gate): `core/config/rationale/precheck-gates.md` (canonical incident g-115-707)

Pattern mirrors Phase 0-pre/0-pre2/0-pre3 verbatim — wm-read → if non-null →
action → wm-set 'null'. The signal payload includes `candidates`,
`candidate_node_key`, `candidate_node_file`, `distinct_count`, `reason`,
so the LLM has the extracted findings + recommended target node without
re-running the gate or re-scanning prose.

```
signal = Phase 0-pre.0d battery payload for force_metric_encoding_pending
         (battery omits fired!=true payloads;
          fallback only if battery errored: Bash: wm-read.sh force_metric_encoding_pending --json)
IF signal is not null AND signal.fired == true:
    Output: "▸ METRIC-ENCODING GATE: force_metric_encoding_pending set ({signal.distinct_count} distinct findings, target node={signal.candidate_node_key}, reason={signal.reason}) — encoding into tree before goal selection"
    # LLM action: encode the extracted findings as Verified Values into the
    # recommended tree node (candidate_node_file). Use the candidates list
    # (each entry "value :: context") to assemble the Verified Values block.
    # If the recommended node feels wrong for the findings (e.g., category
    # match was weak), pick a better-fit node — the gate's suggestion is
    # advisory, not authoritative. tree-edit-since.py probes mtimes, so any
    # in-iteration tree edit clears the gate's preconditions for next time.
    Edit {signal.candidate_node_file} OR /tree edit {better-fit-key}:
        Add a Verified Values entry naming each candidate
        Include the source goal-id + completion timestamp
        Cross-reference rb-917 / g-115-707 for the pattern lineage
    # Stamp the consumer-dispatch timestamp BEFORE clearing (force_metric_encoding_last_dispatch):
    # advance it on ANY handling (encode-and-clear, OR a guard-655 justified no-dispatch
    # clear). Stamp FIRST for interrupt safety (mirrors Phase 0-pre / Phase 0-pre3).
    # Rationale (WHY the stale-sentinel canary is consumption-aware): core/config/rationale/aspirations-precheck-phase-notes.md § 0-pre4 dispatch stamp
    # Then clear (one-shot; iteration-close re-fires the gate if state-update produces
    # new substantive metrics). One call, stamp FIRST (wm-set.sh
    # force_metric_encoding_last_dispatch), then verified-wm-set.sh force_metric_encoding_pending:
    Bash: sentinel-dispatch-close.sh --slot force_metric_encoding_pending
    # Continue to Phase 0.
```

The gate does NOT write `stop-requested` or `stop-loop` — same precheck pattern
as Phase 0-pre/0-pre2/0-pre3. Reversibility: edit `post-state-update-metric-
gate.sh`'s `DISTINCT_COUNT_THRESHOLD` to a high value (e.g. 999) to stop
sentinel writes without touching this consumer.

## Phase 0-pre5: Pipeline-Reconcile Gate (rb-428 family)

Runs AFTER the metric-encoding gate, BEFORE Phase 0 completion checks. Consumes
the `pipeline_reconcile_pending` WM sentinel set by `iteration-close.sh
do_state_update` (Step 8.79b domain-overlay seam) when the just-closed goal was
**pipeline-affecting** — a goal that touched the domain's external lead/outreach/
contact pipeline. Forces a reconcile before goal selection so external pipeline
state (e.g. a remote CRM or external pipeline store) is never left stale after a
relevant goal closes — the freshness guarantee the hook exists to provide.

Domain-agnostic by construction: the sentinel JSON NAMES the skill to invoke
(`signal.skill`, set by the domain gate at
`$WORLD_DIR/scripts/pipeline-reconcile-gate.sh`). This phase invokes whatever
skill the domain named — core hardcodes no domain skill. A fresh world that
never sets the sentinel makes this a one-`wm-read` no-op.

Pattern mirrors Phase 0-pre/0-pre2/0-pre3/0-pre4 verbatim — wm-read -> if non-null
-> act -> wm-set 'null'. One-shot with retry: leave the sentinel set if the
reconcile fails so the next iteration retries.

```
signal = Phase 0-pre.0d battery payload for pipeline_reconcile_pending
         (battery omits fired!=true payloads;
          fallback only if battery errored: Bash: wm-read.sh pipeline_reconcile_pending --json)
IF signal is not null AND signal.fired == true:
    skill = signal.skill            # domain-named consumer; core stays agnostic
    goals = signal.goals            # the just-closed pipeline-affecting goal id(s)
    Output: "▸ PIPELINE-RECONCILE GATE: {goals} was pipeline-affecting ({signal.reason}) — invoking {skill} reconcile before goal selection"
    invoke {skill} with args "reconcile --goals {comma-joined goals}"
    # Clear ONLY after the reconcile ran (one-shot; on failure leave the
    # sentinel so the next iteration retries — same fail-open contract as the
    # sibling gates).
    echo 'null' | Bash: verified-wm-set.sh pipeline_reconcile_pending
    # Continue to Phase 0.
```

The gate does NOT write `stop-requested` or `stop-loop` — same precheck pattern
as the sibling sentinel gates. Reversibility: the domain gate's
`PIPELINE_HOOK_ENABLED=0` stops sentinel writes upstream; removing or renaming
`$WORLD_DIR/scripts/pipeline-reconcile-gate.sh` makes the core seam a no-op.
Either disables the feature without touching this consumer.

## Phase 0-pre6: Pre-Apply-Consult Drift Gate (g-115-2201)

Runs AFTER the pipeline-reconcile gate, BEFORE Phase 0 completion checks.
Consumes the `force_pre_apply_consult` WM sentinel set by
`iteration-close.sh do_learning_gate` (via `pre-apply-consult-drift-gate.py`)
when N consecutive framework-touching **deep** closes logged
`retrieval-summary: performed=false` (default N=2, `--threshold`).
`.claude/rules/code-review-protocol.md` step 4 — the pre-apply consultation
(`retrieve.sh` before editing any framework file) — is honor-system and drifted
to a 100% miss rate on framework deep goals (g-115-2194 / g-115-2195 / g-115-2179,
2026-07-14; measured cost ~1h re-deriving a guardrail one `retrieve.sh` would
have surfaced). An advisory cannot fix a 3/3 miss — advisory is what step 4
already is — so this ENFORCES it. Complementary to the per-goal advisory
`pre-apply-consult-gate.py` (g-115-826), which fires BEFORE the edit on any goal
naming a framework file — own-authored included since g-115-2201, which closed the
authorship gap those three misses fell through. This one keys on
`work_class == framework` at CLOSE time, so it still covers framework goals whose
prose never names a file at all.

Pattern mirrors the sibling gates verbatim — wm-read → if non-null → action →
wm-set 'null'. Dormant unless the sentinel is set (only on actual drift), so it
is NOT a tax on every close. Does NOT hard-block the Edit tool (a fail-closed
per-edit gate can wedge the loop, spec WORK item 3) — same non-wedging precheck
pattern as 0-pre..0-pre5.

```
signal = Phase 0-pre.0d battery payload for force_pre_apply_consult
         (fallback only if battery errored: Bash: wm-read.sh force_pre_apply_consult --json)
IF signal is not null:
    Output: "▸ PRE-APPLY-CONSULT DRIFT GATE: force_pre_apply_consult set ({signal.streak} consecutive framework-deep closes with retrieval performed=false, last={signal.goal_id}) — code-review-protocol step 4 skipped {signal.streak}× on framework work."
    # ACT before goal selection — satisfy ONE branch:
    #  (a) DEFAULT: run the pre-apply consult NOW to re-ground in the discipline
    #      and surface guardrails / reasoning-bank entries that constrain
    #      framework edits (this IS the step the drift skipped):
    #        Bash: retrieve.sh --category "code-review-protocol pre-apply consultation framework edit guardrails" --depth shallow
    #      Read the returned reasoning_bank + guardrails. THEN, when THIS
    #      iteration's selected goal touches a framework file (core/, .claude/,
    #      core/config/, world/conventions/), run retrieve.sh again scoped to
    #      that specific fix BEFORE the first Edit (code-review-protocol step 4).
    #  (b) If this iteration's work provably touches NO framework file, log one
    #      line in the journal instead: "PRE-APPLY-CONSULT GATE: not applicable —
    #      no framework edit this iteration" (the ACCEPTANCE "explicitly logging
    #      why it is not applicable" branch).
    # Clear the sentinel after acting (one-shot; iteration-close re-sets it on
    # continued drift — a single framework-deep close that DID consult resets
    # the streak upstream so it never re-fires).
    echo 'null' | Bash: verified-wm-set.sh force_pre_apply_consult
    # Continue to Phase 0.
```

The gate does NOT write `stop-requested` or `stop-loop` — same precheck pattern
as the sibling sentinel gates. Reversibility: raise the drift threshold at the
`pre-apply-consult-drift-gate.py` call site in `iteration-close.sh`
do_learning_gate (`--threshold`, default 2) to an unreachable value to stop
sentinel writes without touching this consumer.

## Phase 0.5.0: Scripted Precheck

A single Python invocation performs the entire precheck sweep (zombies,
pipeline depth, hypothesis health, accuracy, consolidation, unproductive
cycles, user-goal reclassification). Read the JSON summary, act on each
flag, then SKIP directly to Phase 0.5a.

This is the ONLY path. The previous toggle + LLM-fallback pseudocode was
removed 2026-04-20 — the script is the single source of truth. Any bug in
`precheck-eval.py` MUST be fixed in the script, not patched around by
reintroducing a shadow LLM path here.

```
Bash: bash core/scripts/execution-diary.sh phase-start phase-0.5.0-scripted
Bash: bash core/scripts/precheck-flag-apply.sh --run   # run-all --apply, then files the
#   temp-drain / cycles / accuracy goals below; result in the added `flag_apply` key
Bash: bash core/scripts/execution-diary.sh phase-end phase-0.5.0-scripted
# Parse the JSON. `flags[]` entries are prefixed with their subcommand
# (e.g. `zombies:needs_complete_review`) because run-all merges sub-reports.
# Action data lives in `results.<subcommand>.*` — the flag signals which
# action block to enter; the payload lives with the subcommand's result.
#
#   zombies:needs_complete_review      → for each entry in results.zombies.zombies[]:
#                                        FIRST, before any write (rb-8064, g-115-13424): the flag
#                                        can be a union-merge RESURRECTION that other agents are
#                                        already coordinating on, and aspirations-complete.sh
#                                        upserts the archive row but restamps its completed_at
#                                        with the day it runs. Read the coordination channel and
#                                        the owner goals for the aspiration id and follow any ask
#                                        found there:
#                                        `board-read.sh --channel coordination --last 60 | grep -F <asp-id>`
#                                        `aspirations-query.sh --title-contains <asp-id> --goal-status "$(py -3 core/scripts/sq013-dedup-probe.py --corpus-statuses)"`
#                                        route by entry.kind (rb-4906 — the asp-352 mis-route):
#                                        · all_terminal (every non-recurring goal already
#                                          terminal; unfinished EMPTY) → invoke
#                                          /aspirations-complete-review (NOT "Phase 7.4"). The
#                                          skill self-discriminates: no-recurring falls through
#                                          7.4's empty-unfinished fast-path to the Phase 7
#                                          fully-complete gate → aspirations-complete.sh
#                                          (all-terminal; a supply_evidence.needle record is
#                                          REFUSED without --needle-satisfied proof, g-357-86);
#                                          has_recurring → Phase 7's functionally-complete
#                                          stamp. Do NOT attempt complete-intent.sh — its
#                                          evidence gate is unsatisfiable with no open goals
#                                          (asp-352).
#                                        · blocked_stale (high completion, only blocked-and-
#                                          stale trailing goals, AND a usable `motivation`)
#                                          → invoke /aspirations-complete-review Phase 7.4
#                                          (intent-satisfaction), reason="zombie-scan" —
#                                          trailing blocked goals need intent-supersession.
#   zombies:needs_retire_or_normal_close → for each entry in results.zombies.zombies[] with
#                                        kind == blocked_stale_no_motivation (g-115-4164):
#                                        the blocked_stale profile on an aspiration whose
#                                        `motivation` yields no usable tokens. Do NOT send it
#                                        to Phase 7.4 — complete-intent.sh validates the
#                                        rationale by quoting that motivation, so with none
#                                        the flag can never be discharged and re-fires every
#                                        pass (measured: 3+ consecutive passes, ZDS asp-008).
#                                        Do NOT backfill a motivation to satisfy the gate that
#                                        validates against it, and do NOT stop detecting these.
#                                        Two paths actually discharge it — choose by judgment
#                                        against the aspiration's TITLE and goal history, since
#                                        there is no motivation text to reason from:
#                                        · intent abandoned / superseded → aspirations-retire.sh
#                                        · intent satisfied, only trailing blocked goals remain
#                                          → close those goals with a reason (skipped), which
#                                          makes the aspiration all-terminal, then
#                                          aspirations-complete.sh (no evidence gate). Next
#                                          pass re-detects it as all_terminal if you stop early.
#   pipeline-depth:thin_pipeline       → invoke /create-aspiration from-self
#   pipeline-depth:starvation_promoted → do NOT generate (§4 fail-safe ran; g-353-13767)
#   candidate-intake:candidate_intake_promoted → do NOT generate (intake ran where grooming
#                                        is declined, oldest above LWM; g-391-215, g-353-13754)
#   hypothesis-health:stalled_pipeline → /review-hypotheses --resolve
#   accuracy:accuracy_low              → filed by flag_apply (Investigate goal naming
#                                        worst_strategies; origin_signal dedup)
#   consolidation:shallow_portfolio    → consolidation pressure — state-update
#                                        scoring handles it (no direct action)
#   consolidation:stalled_aspirations  → surface results.consolidation.stalled[]
#                                        in output for user visibility
#   cycles:cycles_detected             → filed by flag_apply (one Investigate goal per
#                                        cycles[] entry, shaped by entry.reason; deduped)
#   user-goals:reclassifiable_user_goals → for each entry in
#                                        results.user-goals.candidates[]:
#                                        SKIP deliberate_kept[] (g-115-16546); else update-goal.
#   temp-pressure:temp_drain_needed    → filed by flag_apply: suggested_goal VERBATIM
#                                        (intended_agent = the temp OWNER; /drain-temp is
#                                        bound-agent-scoped, g-115-2979, rb-3876) into that
#                                        agent's own maintenance home (g-115-7347).
#                                        Suppressed while an open drain goal
#                                        exists (temp_drain_pending); +temp_pressure_warn: info.
#   Check flag_apply.errors: a goal it could not dedup-probe or add is NOT filed.
#   temp-pressure:temp_drain_stalled   → the open drain goal (escalation.goal_id) outlived
#                                        drain_goal_max_age_hours at pressure >= threshold
#                                        (g-115-3774). ACTION: /drain-temp THIS
#                                        iteration — no second goal, no scorer wait.
```

## Phase 0.5b.1b: Inbox-Alert Age Escalation (g-115-848 — closes g-115-822 finding 2)

Sibling to Phase 0.5b.1 — but the surface scanned is the GOAL QUEUE
(asp-115) instead of the working-memory `known_blockers` slot. When
`world/scripts/alert-sweep.sh` files an Unblock goal for an inbound alert
email it stamps `origin_signal=f"alert-email:{s3_key}"`. If no agent claims
that Unblock within a few hours, the alert silently ages — no upstream
escalation existed before this phase. The bash gate consolidates the
scan + cooldown + notify logic into a single script call (rb-428 pattern).

Rationale (WHY severity ladder and shared cooldown): `core/config/rationale/precheck-gates.md`

Fail-open at every layer: missing config, daemon unreachable, missing
asp-115, a failed board scan (-> empty cooldown set, everything eligible
fires), and per-goal email-send failures all log to stderr and continue.
`inbox-alert-age-check.py` posts the `inbox-alert-aged` board breadcrumb it
reads back as the shared cooldown; the SKILL.md call is the single invoker.

```
# Always-run safety gate (g-115-1526) — NOT meter-gated. This gate escalates
# aged unclaimed alert-derived Unblock goals to the user (external party), so it
# must fire reliably even in the tight zone; the cost is one daemon read +
# cooldown check. Sibling of the always-run handoff-aging-check (Phase 0.5b.2b);
# both notification-age safety gates always run. (Medium tier never dropped it
# anyway — zone_drops=[deferrable] only — but the prior `meter check` call
# emitted a spurious unknown-sweep WARN every iteration; sweep_tier() now
# registers it always-run.)
Bash: bash core/scripts/inbox-alert-age-check.sh --apply
# Iterates asp-115 (the alert-sweep target queue). For each UNCLAIMED Unblock
# goal — status `pending` AND no `claimed_by` (since 2026-08-16, g-115-5929:
# the prior pending/in-progress predicate never read claimed_by, so a goal
# claimed 9h after filing was still escalated as "no agent has claimed it" 7
# days later; a stale claim on a dead session is released by the stranded-claim
# sweep and re-enters this population) — with origin_signal=alert-email:*
# whose age >= threshold:
#   - Scans the coordination board for a recent `inbox-alert-aged` breadcrumb
#     for this goal_id from ANY agent (shared+durable cooldown, g-115-1533).
#   - On miss: routes the escalation through notification_routing_gate.decide
#     (category `blocker`, g-115-5825 user directive) — SUPPRESSED (no user
#     email; the board breadcrumb below IS the fleet-side destination) unless
#     the alert text names a human-only class, in which case it fires the
#     email-send.sh notification as before (subject "Unclaimed alert >Nh:
#     <goal title>", body includes goal_id + classifier subject + age + severity).
#   - Posts an `inbox-alert-aged,<goal_id>,severity:<sev>` board breadcrumb
#     regardless of email/routing outcome (prevents retry storm on transient email
#     failures — the breadcrumb IS the shared cooldown the next sweep reads).
# JSON output includes `applied`, `skipped_cooldown`, and `failed`. Failure
# counts are stderr-noted only — they do NOT block precheck.
```

## Phase 0.5b.1c: User-Blocker Digest Escalation (g-115-3926)

The DELIVERY-CHANNEL sibling of 0.5b.1 / 0.5b.1b / 0.5b.2 / 0.5b.2b. Those four
are each individually correct and **all of them post to the coordination board**,
which is agent-to-agent. That is structurally incapable of discharging a goal
whose blocking condition is a HUMAN action: no agent reading the board can
perform it.

Rationale (WHY g-326-70 reached the user through no sibling sweep): core/config/rationale/aspirations-precheck-phase-notes.md § 0.5b.1c why it exists

First live run measured **29 user-participant goals, 14 aged past 48h with no
escalation ever sent, oldest 186h (7.75 days).** Re-measured 2026-08-08 under the
fixed cadence: **50 scanned, 36 eligible (14 deliberate, correctly excluded),
ages 8h-463h** — the age filter's removal accounts for 5 of those 36; the other
31 would have qualified under the old 48h threshold too.

Tier is **always-run**, matching its four notification-age siblings — it
notifies an EXTERNAL party, so it must fire even in the tight zone.

```
Bash: bash core/scripts/user-blocker-escalation-check.sh --apply
# Population is IMPORTED from audit-user-to-agent.py's `_find_user_participant_goals`
# (non-terminal + `user` in participants) — never re-derived here (guard-1802).
#
# ONE DIGEST, NOT N EMAILS (reclaim-routed-work.md rule 5). All eligible goals
# produce ONE email, oldest first.
#
# THE TRIGGER IS A FIXED 72h SCHEDULE, NOT AN AGE CROSSING (D2, g-115-4963).
# It fires when `cadence_hours` has elapsed since the LAST DIGEST — goal age
# decides nothing and there is no per-goal cooldown, so anything still waiting
# on the user is on every digest until it is discharged. Never add an age predicate.
#
# AN EMPTY LIST STILL SENDS — the short all-clear (D3). Silence is the regression,
# and it is invisible: a skipped send and a quiet week look the same.
#
# Category is `blocker` for a populated digest (it selects the SendErrorAlert
# transport). The all-clear sends as `info` instead.
#
# Goals whose origin_signal marks deliberate user routing (asp-314's park) are
# REPORTED with reason=deliberate_user_routing, never emailed.
#
# No schedule marker is recorded when delivery FAILS.
#
# Fail-open at every layer EXCEPT the schedule gate, which fails CLOSED: this
# phase runs on every loop iteration, so an unreadable clock failing open to
# "send now" would mail the user on every iteration. Always exits 0.
#
# JSON output carries scanned/eligible/applied/all_clear/unknown_age,
# schedule{due,reason,read_ok,hours_since_last_digest,hours_until_next} and
# delivery{attempted,shape,ok,...}. Read `delivery`, not `applied`, to tell
# whether anything was sent — on a sent all-clear `applied` is legitimately 0.
# Cadence: core/config/aspirations.yaml → user_blocker_escalation.cadence_hours (72).
# Rationale (WHY the schedule, all-clear and fail-closed gate): core/config/rationale/aspirations-precheck-phase-notes.md § 0.5b.1c digest contract
```

## Phase 0.5b.2: Dependency Timeout Escalation

Proactive escalation for dependency-blocked goals approaching
`multi_agent.dependency_timeout_hours`. Bash-enforced by
`dependency-timeout-check.sh` (g-115-3124).

Rationale (WHY the one escalation phase missing from the table never fired): core/config/rationale/aspirations-precheck-phase-notes.md § 0.5b.2 phase-table row

Tier is **always-run**, matching its two always-run siblings (0.5b.1b, 0.5b.2b)
-- do NOT `meter check` it. An escalation that fires only when budget permits is
precisely the defect being fixed.

```
Bash: bash core/scripts/dependency-timeout-check.sh --apply

The script owns the DURABLE half, deterministically:
  escalated  -> one coordination-board post per aged dependency. That post IS
                the shared cooldown record. It deliberately REPLACES the
                per-agent WM `proactive_escalation_log`, which both siblings
                abandoned (g-115-1531): a per-agent slot lets all N agents
                escalate the same world goal independently, and does not
                survive a WM reset. Here the action is "email the human", so a
                per-agent cooldown would put N copies in the user's inbox.
  boosted    -> roots flipped to HIGH (agent-resolvable, still pending).

The LLM owns ONLY the transport half:
FOR EACH entry in needs_user_notification:
    Notify the user about the stale dependency.
    (Check world/forged-skills.yaml for a skill whose triggers match
    "notify the user" and invoke it with entry.subject and entry.message.
    If no matching skill is registered, fall back to a participants:
    [agent, user] goal via aspirations-add-goal.sh. Never block on
    notification failure.)

A send failure cannot cause a duplicate-escalation storm: the board cooldown
was already written by the script, so the next sweep stands down regardless.
IF failed is non-empty: surface it. The sweep is fail-open and retries next run.
```

## Phase 0.5b.2b: Handoff Aging Escalation (Item 3; bash-enforced g-115-1524)

Cross-agent handoff goals that sit in the world+agent queues past
`handoff_aging.escalate_hours` (default 72) get a coordination-board
visibility note so the target agent doesn't miss them. Goal-selector already
applies an escalating scoring bonus after `warn_hours`; this phase is the
visibility escalation beyond that.

Bash-enforced (g-115-1524): the previous LLM-iterated pseudocode had NO bash
backstop and silently skipped under abbreviation — a fresh-eyes-review on
2026-06-18 found 6 handoffs aged 78-782h with an EMPTY escalation log.
`handoff-aging-check.{py,sh}` consolidates the scan + cooldown + board-post
into one script call (rb-428 sentinel-gate family), the bash-enforced sibling
of Phase 0.5b.1b's `inbox-alert-age-check`. Runs unconditionally (no
budget-meter gate — same as the original pseudocode; it is a cheap single
daemon read + a safety gate whose whole point is that it ALWAYS runs).

```
Bash: bash core/scripts/handoff-aging-check.sh --apply
# Iterates world + agent queues. For each pending/in-progress goal with
# handoff_to != self AND handoff_created_at age >= handoff_aging.escalate_hours
# AND no cooldown entry within escalate_hours: posts a coordination-board note
# (msg "Handoff aged Nh: <title> [<id>] waiting on <ht>", tags
# handoff-aged,<id>,<handoff_to>) and appends a cooldown entry keyed
# handoff_<id> to wm.proactive_escalation_log. Single-invoker, idempotent
# (cooldown), fail-open at every layer (additive board escalation — a missing
# source just escalates fewer this run; contrast defer-recheck.py's guard-383
# fatal posture, which protects a DESTRUCTIVE defer-clear). JSON output:
# applied / skipped_cooldown / failed.
#
# INBOUND PASS (g-115-5811) — READ THE `inbound` KEY, IT IS REPORT-ONLY.
# The block above is OUTBOUND (work routed AWAY from self) and it self-escalates
# via the board. The `inbound` key is the mirror — pending goals routed TO self
# via intended_agent or handoff_to, which nothing aged before g-115-5811 — and
# it posts NOTHING, because its reader is the agent already running this phase.
# So it is inert unless you actually read it. That is the whole wiring:
#   inbound.reported          -> every aged HIGH (never capped) + the oldest few
#   inbound.aged_count        -> how many are past escalate_hours
#   inbound.suppressed_count  -> how many aged rows the cap did NOT show
#   inbound.age_basis         -> per row: handoff_created_at | created_at | started
# TREAT A REPORTED HIGH ROW AS A SELECTION SIGNAL for this iteration, not as
# background noise: the two incidents that motivated this pass were both HIGH
# goals sitting pending (one a user directive through four cycles, one 111h
# after its block cleared), each found only by an unrelated hand sweep.
# CAVEAT ON THE AGE, so it is not over-read: on most rows `age_basis` is
# `created_at`, meaning "how long this goal has existed", NOT "how long it has
# been routed to you" — measured live, only 2 of 196 inbound rows carry a real
# handoff_created_at. Old-by-created_at is a prompt to look, not proof of
# neglect. `inbound.scanned_pending` / `matched_count` state the population the
# bounded view was drawn from, so a short list is never mistaken for a short queue.
```

Note: the target agent ALSO picks this up via its boot-time pending-handoffs
scan (boot/SKILL.md Step 1.7) and via goal-selector's escalating handoff_bonus.

## Phase 0.5b.3: Structured Precondition Auto-Clear Sweep

Counterpart to the pre-claim re-check in aspirations-execute. Scans goals
deferred due to unmet structured preconditions and auto-clears the deferral
when the predicates now pass. Without this sweep, a goal deferred by the
pre-claim re-check would only re-enter the pool after the 120h
`defer_reason_timeout_hours` fail-open — unacceptable latency when the
dependency is actually satisfied minutes later.

See `core/config/conventions/preconditions.md` for predicate semantics.

Bash-enforced (g-302-02): the previous LLM-iterated loop was replaced by a
single Python pass that calls `predicate.evaluate_all` in-process. This
avoids the vacuous-truth bug at the CLI exit-code level — when a goal's
preconditions list contains ONLY string/free-form entries, the pre-filter
yields zero structured predicates and the script SKIPS rather than
clearing (zero predicates ≠ "all pass"). Mirrors `defer-recheck.sh /
blocker-recheck.sh / monitor-stale-check.sh`
bash-consolidation pattern (rb-428 family).

```
Bash: bash core/scripts/precondition-defer-recheck.sh --max-age-hours 2 --apply
# Iterates world + agent active queues. For each goal with defer_reason
# starting "precondition_unmet:" and age >= --max-age-hours:
#   - Pre-filters verification.preconditions for dict-structured entries
#     (mirrors goal-selector.py L967-981).
#   - If pre-filter empty: SKIP with reason="no structured preconditions
#     to evaluate — defer is free-form, LLM judgment required". Do NOT clear.
#   - Else: predicate.evaluate_all(struct_pcs, mode="all"). When ALL pass,
#     clear defer_reason + defer_reason_set_at via aspirations.py update-goal.
# Metrics log: <WORLD_PATH>/precondition-defer-recheck-metrics.jsonl
# (run_summary per call; precondition_defer_cleared per actual clear).
# Fail-open at every layer: exits 0 even on partial failures.
```

Cost: one Python pass over active queues per iteration, in-process predicate
evaluation. Cheap predicates (`file_exists_after`, `goal_completed_after`,
`file_check`) are local I/O. `command_succeeds` is subject to its configured
timeout and allowlist; `metric_threshold` invokes its allowlisted script.

## Phase 0.5b.4: Stale-Defer Dependency Sweep (g-115-154)

Counterpart to Phase 0.5b.3 for free-form dependency defers. Scans goals
whose `defer_reason` names one or more dependency goal-ids (`g-NNN-NN`) and
auto-clears the defer when ALL cited deps are `status: completed`.

Rationale (WHY stale-defer dependency sweep): `core/config/rationale/precheck-gates.md`

```
Bash: bash core/scripts/defer-recheck.sh --max-age-hours 2 --apply
# Reads world+agent queues, sweeps eligible goals in one pass.
# `cleared` count in JSON output names the goal-ids whose defer was lifted.
# Fail-open: script exits 0 on all paths; a non-zero exit is a script bug.
```

## Phase 0.5c.1: Recurring-Goal Starvation Detector (g-115-3921)

Every OTHER recurring-cadence detector is CLOSE-TRIGGERED: the streak-break
canary is emitted by `cmd_complete_by`, so a recurring goal that closes LATE
produces a signal while one that simply STOPS closing produces nothing.
`cadence-stale-canary.py` covers the seven skill-invocation cadences and has no
analogue for a goal record. This phase watches the open-loop case.

Runs AFTER Phase 0.5c so any legitimately-shelved goal has already had its
`lastAchievedAt` advanced — but it does not DEPEND on that, because it
re-evaluates the same gates live (0.5c is `deferrable`; a meter drop skips
it). Tier is `medium`, not `deferrable`: a detector that exists because a
5-day blind spot went unnoticed must not be the first thing dropped, and its
cost is one daemon read plus a median.

```
Bash: bash core/scripts/recurring-starvation-check.sh --apply --max-file 1
# Reports EVERY starved recurring goal (age > 3 x basis) but files at most ONE
# Unblock per run, worst overdue-ratio first, deduped on the exact
# origin_signal `unblock:recurring-starved-<goal-id>`.
#
# Read the SUMMARY LINE, not just the FILED line: the cap bounds what is filed,
# never what is found, and a count that stays high across iterations is the finding.
#
# Two evidence gates, both reported in the summary (guard-138):
#   basis_suppressed=N — declared interval_hours is frequently aspirational,
#     so the multiple is taken against max(interval, demonstrated p50). Do NOT
#     quote a declared-interval ratio as urgency without checking the basis column.
#   shelved=N — a goal whose preconditions/fire_when currently FAIL is parked,
#     not starved. Same evaluator and same gate-gathering as Phase 0.5c.
# Fail-open: always exits 0.
# Rationale (WHY the cap hides a clustered starvation): core/config/rationale/aspirations-precheck-phase-notes.md § 0.5c.1 starved report
```
