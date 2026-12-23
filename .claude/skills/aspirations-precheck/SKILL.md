---
name: aspirations-precheck
description: "Runs pre-selection checks at the start of every aspirations-loop iteration: completion runners, aspiration health, guardrail checks, blocker resolution re-probe, zombie-aspiration scan (Phase 0.5.0a), and recurring-goal surfacing. Use whenever the aspirations loop starts a new iteration and needs to tidy state before /aspirations-select runs. Internal sub-skill — invoked only from inside the orchestrator, never by the user."
user-invocable: false
parent-skill: aspirations
conventions: [aspirations, infrastructure, goal-schemas]
minimum_mode: autonomous
execution_history:
  total_invocations: 0
  outcome_tracking:
    successful: 0
    unsuccessful: 0
    success_rate: 0.0
  last_invocation: null
revision_id: "skill-bootstrap-aspirations-precheck-f82982"
previous_revision_id: null
---

# /aspirations-precheck — Pre-Selection Checks

Runs all checks that must happen BEFORE goal selection each iteration.
Ensures completion runners fire, aspiration health is maintained,
guardrails are checked, blockers are resolved, and recurring goals are tracked.

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter.

**Step 0-open: RUN THE ENTRY BATTERY FIRST (g-115-6468)** — one call that IS the
executor for Step 0a's meter start, the entry checks, and every tier-table lane,
then prints a per-stage rc table, FINDINGS ONLY, selection candidates, and a `NEXT ACTION REQUIRED:` imperative. Lane counts are DERIVED —
never re-type one here.

```
Bash: bash core/scripts/iteration-open.sh --apply   # timeout 480000 (g-115-7844)
```

It SUBSUMES Step 0a and the always-run, medium AND deferrable phase bodies below —
do NOT also run them, or the `--apply` lanes escalate twice. Dispose what it prints,
then go to selection. Run the standalone fallback (tier table) on `wrapper_failed`
or a BLIND lane. NEVER judge a KILLED run by
rc+bytes — a severed capture reads identical; a `precheck-end` in
`precheck-drops.jsonl` at/after its `start_ms` means it FINISHED, so
re-running double-applies (guard-6634). Empty stdout at rc≠0 is BLIND
(g-115-7844). `--dry-run` lists lanes and wiring status; an undispatched one
prints `not-yet-wired`, not nothing. The **deferrable** tier is the
`deferrable-battery` stage (g-115-8001); a cadence FIRE finding is dispatched by the
cadence loop below — never re-run that battery (FIRE counters).

⚠ Tiers run by being STAGES in iteration-open.sh, never by a sentence here (g-115-7847).

Rationale, composition contract, worker-vs-reducer meter split: the
`core/scripts/iteration-open.py` docstring; dark-window trace and
execution-record design: `core/scripts/precheck-medium-battery.py`.

**Step 0a: Budget Meter Start (Magic Wand 2 — g-115-509)** — *fallback only when
Step 0-open did not run; it calls this itself.* Initialize the
precheck cost meter. The meter returns "drop" for deferrable sweeps ONLY when
the zone is `tight` (`zone_drop_rules.tight`) and the call lacks `--zone-exempt`
(the deferrable battery passes it: g-115-14230). Always-run sweeps (Phase 0-pre,
0-pre2, 0-pre3) NEVER drop. The former wall-clock drop path was REMOVED
(g-115-1489: `elapsed` measured LLM latency between calls, not script cost).
elapsed-ms is still logged for telemetry. Decisions log to `agents/<agent>/session/precheck-drops.jsonl`.

```
Bash: bash core/scripts/aspirations-precheck-budget-meter.sh start
```

Before any sweep that the table below marks as `medium` or `deferrable`, call
`meter check <sweep-name>` and skip the phase when the response is `drop`.
Always-run sweeps skip the check (they never drop). At the bottom of this
SKILL.md (after Phase 1) call `meter end` to write the summary record.

The **Invocation** column is the exact command (g-115-6207 — 4 of the names
below did NOT resolve to a runnable command by name alone, and every one of
those failures prints to stderr and exits non-zero, which a batched
`2>/dev/null` loop renders as an empty-stdout all-clear). Sweep NAME ≠ script
name for the two reclaim rows; subcommands are REQUIRED where shown; the
sentinel/cadence/always-run battery rows are dispatched by their battery, not
standalone scripts. The always-run rows also name a standalone fallback — those
scripts DO exist independently and are what a blind battery falls back to; the
column half is not a duplicate. Phase bodies below remain the authority on flags (--apply forms);
this column mirrors them. rc convention: rc=1 is AMBIGUOUS. precheck-eval
run-all exits 1 on ACTIONABLE FINDINGS; l1-skew-check --cadence exits 1 with
ZERO output as a documented silent noop. Judge by OUTPUT, not rc alone.
Every invocation below was run 2026-08-14 with rc recorded (report forms).

**Phase BODIES live in a three-part digest** (g-115-6583): the deferrable sweeps,
the always-run and medium lanes the entry battery runs, and the seven sentinel
consumers (0-pre..0-pre6). The table above carries each lane's exact Invocation,
so the common path needs no load. When a lane printed a finding, read BLIND, or a
sentinel was set, run the call on its `▸ Body` line: it prints that one section. Follow it.

Every `## Phase` header, `meter check`, and `IF decision == "drop"` line stays
INLINE below — those are control flow, not prose.

Every row is DISPATCHED by `iteration-open.sh`; Invocation is its FALLBACK for a blind lane.

| Phase | Sweep name (for `meter check`) | Tier | Invocation (exact) |
|---|---|---|---|
| 0-pre | tree-debt-gate | always-run | dispatched by `bash core/scripts/precheck-sentinel-battery.sh` (Phase 0-pre.0d) → this file's Phase 0-pre section; no standalone script |
| 0-pre2 | experience-archival-gate | always-run | same battery → Phase 0-pre2 section |
| 0-pre2.5 | evolution-finalize-gate | always-run | same battery → Phase 0-pre2.5 section |
| 0-pre3 | fresh-eyes-code-gate | always-run | same battery → Phase 0-pre3 section |
| 0 (Recurring Safety Net) | aspirations-recover-recurring | medium | `bash core/scripts/aspirations-recover-recurring.sh --source world` then `--source agent` |
| 0 (Monitor Stale) | monitor-stale-check | medium | `bash core/scripts/monitor-stale-check.sh --apply` |
| 0.5.0 | precheck-eval | medium | `bash core/scripts/precheck-flag-apply.sh --run` (runs `precheck-eval.sh run-all --apply`) |
| 0.5b.0.5 | blocker-recheck | medium | `bash core/scripts/blocker-recheck.sh --max-age-hours <config.proactive_escalation.blocker_age_hours> --apply` |
| 0.5b.1b | inbox-alert-age-check | always-run | dispatched by `bash core/scripts/precheck-always-run-battery.sh --apply` (Phase 0-pre.0e) → this file's Phase 0.5b.1b section; standalone fallback `bash core/scripts/inbox-alert-age-check.sh --apply` |
| 0.5b.1c | user-blocker-escalation-check | always-run | same battery → Phase 0.5b.1c section; standalone fallback `bash core/scripts/user-blocker-escalation-check.sh --apply` |
| 0.5b.2 | dependency-timeout-check | always-run | same battery → Phase 0.5b.2 section; standalone fallback `bash core/scripts/dependency-timeout-check.sh --apply` |
| 0.5b.1d | directive-mix-check | always-run | dispatched by the ALWAYS-RUN battery (Phase 0-pre.0e); standalone fallback `bash core/scripts/directive-mix-check.sh`. Read-only, no --apply. Surfaces directive-vs-actual close mix; finding is `on_directive_ok=false`. OBSERVABILITY ONLY — never a selection override (scorer sovereignty; rb-5003 surfacing != eliciting) |
| 0.5b.1e | inbound-drain | always-run | dispatched by the ALWAYS-RUN battery (Phase 0-pre.0e); standalone fallback `bash core/scripts/inbound-drain-run.sh --apply --json`. Audited entry point for the `inbound-drain` Pattern B executable hook slot; reports `no-slot` / `not-a-vessel`, never a bare 0 |
| 0.5b.1f | pending-questions-migrate | always-run | dispatched by the ALWAYS-RUN battery; standalone `bash core/scripts/pending-questions-migrate.sh --apply`. Files this agent's legacy open questions as goals; finds are `filed`, `left_behind` |
| 0.5b.1g | booked-run | always-run | ALWAYS-RUN battery; standalone `bash core/scripts/booked-run.sh tick --apply --json`. `failed` or `stuck`: `core/config/conventions/booked-run.md` |
| 0.5b.2b | handoff-aging-check | always-run | same battery → Phase 0.5b.2b section; standalone fallback `bash core/scripts/handoff-aging-check.sh --apply` |
| 0.5b.2c | board-ask-age-check | always-run | ALWAYS-RUN battery; standalone `bash core/scripts/board-ask-age-check.sh --apply`. `own_aging_count`: `board-triage.sh scan`; `takeover_eligible_count`: `board-triage.sh take --msg-id <id>` (`load-conventions.sh board`); `wedge_unanswered_count`: `--apply` files an Unblock (g-378-18896) |
| 0.5b.3 | precondition-defer-recheck | medium | `bash core/scripts/precondition-defer-recheck.sh --max-age-hours 2 --apply` (flag is a MINIMUM floor) |
| 0.5b.4 | defer-recheck | medium | `bash core/scripts/defer-recheck.sh --max-age-hours 2 --apply` |
| 0.5b.4a | defer-citation-parity-check | medium | `bash core/scripts/defer-citation-parity-check.sh`. Report-only, no --apply. Reports the population defer-recheck skips: a defer_reason naming a dependency in a form its id-extractor cannot capture. Dispatched since g-115-10477; this ROW was missing until g-374-64, so COVERAGE undercounted it |
| 0.5b.4b | defer-scope-coverage | medium | `bash core/scripts/defer-scope-coverage.sh --output json` (`--output json` REQUIRED — the default is human text, which the battery classifies BLIND). Report-only, never --apply: a scope inferred from prose is a guess laundered into a fact (reclaim-routed-work r2). Finding is `total_keyable`, never `total_unkeyable` (the floor). g-115-3939 |
| 0.5b.6 | parent-supersession-sweep | deferrable | `bash core/scripts/parent-supersession-sweep.sh --max-age-hours 24 --min-siblings 2 --apply` |
| 0.5b.7 | unblock-parent-status-sweep | deferrable | `bash core/scripts/unblock-parent-status-sweep.sh --apply` |
| 0.5b.8 | routing-audit-target-status-sweep | deferrable | `bash core/scripts/routing-audit-target-status-sweep.sh --apply` |
| 0.5b.9 | credential-defer-recheck | deferrable | `bash core/scripts/credential-defer-recheck.sh --apply` |
| 0.5b.10 | defer-drift-check | deferrable | `bash core/scripts/defer-drift-check.sh --apply --output json` |
| 0.5b.11 | reason-less-blocked-check | deferrable | `bash core/scripts/reason-less-blocked-check.sh --apply --output json` |
| 0.5b.12 | blocked-signal-resolution-check | deferrable | `bash core/scripts/blocked-signal-resolution-check.sh --post-routing --output json` |
| 0.5b.13 | reclaim-defer-audit | deferrable | `bash core/scripts/audit-deferred-defers.sh --output json` (script name ≠ sweep name — lane B of reclaim-routed-work.md) |
| 0.5b.14 | reclaim-user-participant-audit | deferrable | `bash core/scripts/audit-user-to-agent.sh --output json` (script name ≠ sweep name — lane P) |
| 0.5b.15 | human-blocked-defer-join | deferrable | `bash core/scripts/human-blocked-defer-join.sh --output json` |
| 0.5b.16 | dependency-cycle-check | deferrable | `bash core/scripts/dependency-cycle-check.sh --output json` |
| 0.5b.17 | hypothesis-terminal-goal-check | deferrable | `bash core/scripts/hypothesis-terminal-goal-check.sh --output json` |
| 0.5b.18 | locus-sweep | deferrable | `bash core/scripts/locus-sweep.sh --output json` (read-only census — the only lane that asks WHERE, not when) |
| 0.5b.19 | self-blocked-defer-sweep | deferrable | `py -3 core/scripts/self-blocked-defer-sweep.py --json` (.py only; `--json`, NOT `--output json`) |
| 0.5b.20 | phantom-goal-audit | deferrable | `py -3 core/scripts/phantom-goal-audit.py audit` (positional REQUIRED; no `--json` flag exists) |
| 0.5b.21 | hardcoded-scope-audit | deferrable | `source core/scripts/_paths.sh && py -3 core/scripts/hardcoded-scope-audit.py --json` (the `source` is load-bearing) |
| 0.5b.22 | closed-against-own-note-check | deferrable | `bash core/scripts/closed-against-own-note-check.sh --min-confidence high` (report-only BY DESIGN — no --apply path exists and none may be added: a wrong auto-close is not cheap. HIGH tier only — medium precision is ~50% because "reopened" fires on ordinary prose. `--json`, NOT `--output json`) |
| 0.5b.23 | abandoned-claim-check | deferrable | `bash core/scripts/abandoned-claim-check.sh --apply` (`.sh` REQUIRED, guard-3864: only it reads AUTHORITATIVELY. RELEASABLE rows only) |
| 0.5b.24 | detector-audit-resolution-sweep | deferrable | `bash core/scripts/detector-audit-resolution-sweep.sh --apply --output json` (not yet dispatched by iteration-open) |
| 0.5c | recurring-precondition-sweep | deferrable | `py -3 core/scripts/recurring-precondition-sweep.py` (.py ONLY — no .sh wrapper exists) |
| 0.5c.1 | recurring-starvation-check | medium | `bash core/scripts/recurring-starvation-check.sh --apply --max-file 1` |
| 0.5e | fresh-eyes-cadence | deferrable | checked inside `bash core/scripts/precheck-cadence-battery.sh` (Phase 0.5e Cadence Battery) — do NOT meter-check or invoke separately |
| 0.5e.5 | fresh-eyes-program-cadence | deferrable | same cadence battery |
| 0.5e.7 | fresh-eyes-tree-cadence | deferrable | same cadence battery |
| 0.5e.9 | strategic-scan-cadence | deferrable | same cadence battery |
| 0.5f | felt-sense-cadence | deferrable | same cadence battery |
| 0.5g | l1-skew-cadence | deferrable | `bash core/scripts/l1-skew-check.sh --cadence --post-board` |
| 0.5g.5 | scar-tissue-cadence | deferrable | `bash core/scripts/scar-tissue-check.sh --cadence --post-board` |
| 0.5g.6 | completed-not-closed-cadence | deferrable | `bash core/scripts/completed-not-closed-triage.sh --cadence --post-board` |
| 0.5g.7 | completed-not-closed-drain | always-run | dispatched by the ALWAYS-RUN battery (Phase 0-pre.0e; named in full because the nearest preceding rows are the CADENCE battery's) → Phase 0.5g.7, which RE-RUNS `bash core/scripts/completed-not-closed-slate.sh --peers` for the ROWS — the battery reports `slate=N`, a count. Sweep name ≠ script name |
| 0.5g.8 | world-script-crlf-check | always-run | dispatched by the ALWAYS-RUN battery (Phase 0-pre.0e); standalone fallback `bash core/scripts/world-script-crlf-check.sh`. Report-only, no --apply. WHY in the script docstring (g-115-7288) |
| 0.5g.9 | close-phase-skip-check | always-run | dispatched by the ALWAYS-RUN battery (Phase 0-pre.0e); standalone fallback `bash core/scripts/close-phase-skip-check.sh`. Report-only, no --apply. n/a on a worker (state-update is reducer-only). WHY in the script docstring (g-115-8219) |
| 0.5g.10 | tree-write-conflict-check | always-run | dispatched by the ALWAYS-RUN battery (Phase 0-pre.0e), which marks the rows seen as it counts them (a re-run reports 0): read them in the agent's `session/tree-write-conflicts.jsonl` (newest `new_diverged` lines), re-Read each node, and file an Investigate goal only if text is missing. Standalone `bash core/scripts/tree-write-conflict-check.sh --apply`. WHY in the script docstring (g-115-3730) |
| 0.5h | health-regression-cadence | deferrable | `bash core/scripts/health-regression-check.sh --json` (then Phase 0.5h verify/revert steps on a trip) |
| 0.5i | curriculum-cadence | deferrable | same cadence battery |
| 0.5j | evolution-cadence | deferrable | same cadence battery |
| 0.5k.1 | check-stderr-json-merge | deferrable | `py -3 core/scripts/check-stderr-json-merge.py` (rc=1 IS a finding; g-378-19301) |
| 0.5k.2 | check-uncommitted-edits-log-freshness | deferrable | `py -3 core/scripts/check-uncommitted-edits-log-freshness.py` |
| 0.5k.3 | role-multiplier-coverage-audit | deferrable | `py -3 core/scripts/role-multiplier-coverage-audit.py` |
| 0.5k.4 | verify-rb-type-parity | deferrable | `py -3 core/scripts/verify-rb-type-parity.py` |
| 0.5k.5 | hand-command-audit | deferrable | `py -3 core/scripts/hand-command-audit.py` |
| 0.5k.6 | check-agents-parent-dir-sync | deferrable | `py -3 core/scripts/check-agents-parent-dir-sync.py` |
| 0.5k.7 | fromisoformat-idiom-guard | deferrable | `py -3 core/scripts/fromisoformat-idiom-guard.py` (rc=1 IS a finding) |
| 0.5k.8 | hook-slot-contract-check | deferrable | `py -3 core/scripts/hook-slot-contract-check.py` (rc=1 IS a finding) |
| 0.5k.9 | narrative-clobber-audit | deferrable | `py -3 core/scripts/narrative-clobber-audit.py` |
| 0.5k.10 | guardrail-pair-audit | deferrable | `bash core/scripts/guardrail-pair-audit.sh` (.sh REQUIRED — guard-3864) |
| 0.5k.11 | dropped-field-audit | deferrable | `py -3 core/scripts/dropped-field-audit.py` (7-20s) |
| 0.5k.12 | unchecked-write-ratchet | deferrable | `bash core/scripts/unchecked-write-ratchet.sh` (.sh REQUIRED) |
| 0.5k.13 | tree-last-updated-drift-check | deferrable | `py -3 core/scripts/tree-last-updated-drift-check.py` |
| 0.5k.14 | goal-field-census-ratchet | deferrable | `bash core/scripts/goal-field-census-ratchet.sh` (.sh REQUIRED) |
| 0.5k.15 | check-tests-no-live-agent-wm | deferrable | `py -3 core/scripts/check-tests-no-live-agent-wm.py` |
| 0.5k.16 | embedded-python-audit | deferrable | `py -3 core/scripts/embedded-python-audit.py` |
| 0.5k.17 | tree-adjudication-scan | deferrable | `py -3 core/scripts/tree-adjudication-scan.py` |
| 0.5k.18 | displaced-id-audit | deferrable | `py -3 core/scripts/displaced-id-ratchet.py` |
| 0.5k.19 | repo-hygiene-sweep | deferrable | `bash core/scripts/repo-hygiene-sweep.sh` HOLD: jobs tick runs it (g-306-710) |
| 0.5k.20 | stalled-goal-ratchet | deferrable | `bash core/scripts/stalled-goal-ratchet.sh` (16-50s) HOLD: read by stalled-goal-ratchet-tick.sh (g-115-12860). Bounds TOTAL non-executable time. `--dry-run --json` for rows |
| 0.5k.21 | domain-term-ratchet | deferrable | `bash core/scripts/domain-term-ratchet.sh` (.sh REQUIRED; ~90s). Peer ids in core but not blocklisted. WHY in the script docstring (g-115-10049) |
| 0.5k.22 | domain-leak-marker-ratchet | deferrable | `bash core/scripts/domain-leak-marker-ratchet.sh` (.sh REQUIRED; ~2s). Tracked files carrying the border-wall opt-out marker. REGRESSED = a new opt-out: fix the leak, never hand-raise the baseline (g-115-10050) |
| 0.5k.23 | domain-leak-hostname-ratchet | deferrable | `bash core/scripts/domain-leak-hostname-ratchet.sh` (.sh REQUIRED; ~12s). Box-hostname hit lines in the seed-shipped files. REGRESSED = a new hostname in a rule, script, convention or config: genericize it, never hand-raise the baseline |
| 0.5k.24 | override-text-goal-id-check | deferrable | `py -3 core/scripts/override-text-goal-id-check.py --json` (rc=1 IS a finding: a filer's fixed override text names a goal id) |

**0.5k lane re-fired on a finding whose owner goal is OPEN and UNCLAIMED:** do NOT compose a new reading paragraph; re-derive the number yourself, then `Bash: recheck-mark.sh --goal <owner-goal-id> --lane <lane> --clause "<one clause>"` (exit 3: owner not eligible), per the Body below.

▸ Body: `bash core/scripts/load-precheck-digest.sh 2 --section 'Phase 0.5k'`. g-115-11721.

Fail-open: any meter error returns `run`. The meter is velocity optimization,
not safety gating — never block the loop on a meter bug.

## Inputs (from orchestrator)

- Aspirations compact data (`load-aspirations-compact.sh`, when a phase needs it)

## Outputs (to orchestrator)

- Compact aspirations refreshed in context
- Blockers updated in working memory
- Any auto-completed goals logged

## Phase 0-pre.0: Live Partner Snapshot

One call runs this phase and the four below, in order, each lane's own script
unchanged. It prints each lane's lines as they were, then
`[residue] <lane> (phase <id>): ok | surfaced (N lines) | failed (<why>)`. It
exits 0, and a failed or hung lane (80 s cap) never stops the next.

```
Bash: bash core/scripts/precheck-residue-battery.sh --block early   # timeout 600000
```

Act on each lane's lines as its section below says. Only when the battery
itself fails (no `[residue]` lines), run each section's own command in order.

Partner lines: each partner's live claims from both claim surfaces
(`core/config/conventions/coordination.md` "in_flight Field"), falling back to
`last_active`, plus the inbox-alert backlog line (g-115-849) when above zero.
Keep them in context: select drops claimed goals, and execute Phase 4 re-reads
team state for the claim-conflict gate. Own command:
`bash core/scripts/team-state-read.sh --json | bash core/scripts/partner-snapshot.sh`

## Phase 0-pre.0a: Partner-Belief Contradiction Check (g-306-29)

Compares each partner's fresh `current_focus` with the domain-belief this agent
holds about it (only beliefs fresh-eyes-review 2.6c wrote with `--domain`).
After N consecutive contradictions (default 2) it lowers or supersedes the held
belief and logs the surprise. Fail-open; one summary line, "clean" when nothing
contradicts. Tunables and flow: the script header. Own command:
`bash core/scripts/belief-contradiction-check.sh`

## Phase 0-pre.0b: Boredom Signal Surface (observability, no action)

The routine-drift line from the `loop_state` counters Phase 4.1 mutates
(`core/config/aspirations-loop-digest.md` §Signal Mutation); nothing for a clean
streak, `⚠ BOREDOM` one routine close before the auto-deep flip. No state
mutation. Own command:
`bash core/scripts/wm-read.sh loop_state --json | bash core/scripts/boredom-surface.sh`

## Phase 0-pre.0c: Stash Carryover Probe (g-115-1133)

Warns on `git stash` entries, which `git status` does not show; quiet when
there are none. Why (g-115-1127): the script's header. Own command:
`bash core/scripts/stash-carryover-probe.sh`

## Phase 0-pre.0c.5: Branch-Stall / Detached-HEAD Probe (g-115-8281)

Two states `git status` calls healthy: a detached HEAD, and the branch ahead of
origin with its oldest unpushed commit past the age threshold. Surface each ▸
line and follow the recovery it names: re-attach the branch, or read
iteration-push's integrate/defer line. Quiet when clean, never a gate.
Thresholds and rationale: the script header and
`core/scripts/tests/test_branch_stall_probe.py`. Own command:
`bash core/scripts/branch-stall-probe.sh`

## Phase 0-pre.0d: Sentinel Battery (g-115-2303 — ONE call replaces the per-phase wm-reads)

*Fallback only: `iteration-open.sh --apply` runs this battery as its
`sentinel-battery` stage, so run it here only when Step 0-open did not run, or
when it read that stage BLIND, or printed a `sentinel-battery` finding: that names
the SET slot but not its payload, which this call's `payload=` line carries.*

One call enumerates the registered sentinel gates (Phases 0-pre..0-pre6) from
`core/scripts/_sentinel_registry.py`, so a new gate needs its registry entry as
well as its consumer phase. Read the COUNT in the all-clear line, not just the
word "all": its N is the battery's OWN registry, not the phases below (g-115-3678).
Rationale (WHY one registry, WHY an unregistered consumer let the all-clear lie): core/config/rationale/aspirations-precheck-phase-notes.md § 0-pre.0d REGISTERED

```
Bash: bash core/scripts/precheck-sentinel-battery.sh
IF output says "all N registered sentinels null — no gates to dispatch":
    SKIP directly past Phases 0-pre..0-pre6 (no per-phase wm-reads needed).
FOR EACH "▸ SENTINEL: <slot> (phase <phase>) payload=<json> → dispatch: <section>" line:
    Handle it via the NAMED phase section below. The payload is on the line —
    do NOT re-run wm-read for that slot. The phase bodies keep ownership of
    action + dispatch-stamp + clear (the battery is READ-ONLY).
IF output reports wrapper_failed or error=...:
    Fall back to the per-phase wm-read preambles below (each phase section
    still documents its slot). The battery must never block the loop.
```

## Phase 0-pre.0e: Always-Run Lane Battery (g-115-6466)

*Fallback only when Step 0-open did not run — `iteration-open.sh --apply`
dispatches this battery itself as its `always-run-battery` stage, so running it
here as well escalates the four `--apply` notification lanes TWICE.*
Sibling of the sentinel battery above, for the always-run tier: one call that
runs the standalone always-run lanes under the meter and prints FINDINGS ONLY.
# Rationale (WHY findings-only, WHY status≠completeness, WHY 0.5g.7 still re-runs): core/config/rationale/always-run-battery.md

```
Bash: bash core/scripts/precheck-always-run-battery.sh --apply
# --apply is REQUIRED, not decorative: the battery defaults to dry-run, so a
# bare call turns all four notification lanes into no-ops and still prints a
# confident "all 5 lanes clean".

IF "all 5 lanes clean" → SKIP the per-lane bodies of 0.5b.1b / 0.5b.1c /
    0.5b.2 / 0.5b.2b; treat 0.5g.7's drain as satisfied-empty this iteration.

IF "NO FINDINGS REACHED — N of 5 lanes blind" → NOT clean. Do not read it as
    clean (guard-4093). Run the named blind lanes' per-phase bodies below.

FOR EACH "▸ FINDING: <lane> (phase <phase>) <detail>" → go to that NAMED phase
    section and do its work. The battery already RAN the lane with --apply, so
    do NOT re-run the four notification lanes; the finding line IS the dispatch.
    0.5g.7 is the exception — it re-runs its slate, because `slate=N` is a count
    and its obligation is a per-item disposition of the rows.

IF wrapper_failed or error=... → fall back to the per-lane invocations in the
    phase sections below. The battery must never block the loop.
```

## Phase 0-pre: Tree-Debt Critical Gate (g-115-81, source-dispatch g-115-721)

▸ Body: `bash core/scripts/load-precheck-digest.sh 3 --section 'Phase 0-pre'`. Read the body when the sentinel battery (Phase 0-pre.0d) printed this phase's sentinel, or failed.

## Phase 0-pre2: Experience Archival Gate (rb-428)

▸ Body: `bash core/scripts/load-precheck-digest.sh 3 --section 'Phase 0-pre2'`. Read the body when the sentinel battery (Phase 0-pre.0d) printed this phase's sentinel, or failed.

## Phase 0-pre2.5: Evolution-Stub Finalize Gate (g-115-2180, rb-428 family)

▸ Body: `bash core/scripts/load-precheck-digest.sh 3 --section 'Phase 0-pre2.5'`. Read the body when the sentinel battery (Phase 0-pre.0d) printed this phase's sentinel, or failed.

## Phase 0-pre3: Fresh-Eyes-Code Dispatch Gate (g-115-281)

▸ Body: `bash core/scripts/load-precheck-digest.sh 3 --section 'Phase 0-pre3'`. Read the body when the sentinel battery (Phase 0-pre.0d) printed this phase's sentinel, or failed.

## Phase 0-pre4: Metric-Encoding Dispatch Gate (g-115-724, rb-917)

▸ Body: `bash core/scripts/load-precheck-digest.sh 3 --section 'Phase 0-pre4'`. Read the body when the sentinel battery (Phase 0-pre.0d) printed this phase's sentinel, or failed.

## Phase 0-pre5: Pipeline-Reconcile Gate (rb-428 family)

▸ Body: `bash core/scripts/load-precheck-digest.sh 3 --section 'Phase 0-pre5'`. Read the body when the sentinel battery (Phase 0-pre.0d) printed this phase's sentinel, or failed.

## Phase 0-pre6: Pre-Apply-Consult Drift Gate (g-115-2201)

▸ Body: `bash core/scripts/load-precheck-digest.sh 3 --section 'Phase 0-pre6'`. Read the body when the sentinel battery (Phase 0-pre.0d) printed this phase's sentinel, or failed.

## Phase 0: Automated Completion Checks

Run completion check runners to auto-detect completed goals.

### File Existence Checks
```
Bash: bash core/scripts/completion-candidates.sh    # read-only; degraded=true means a queue was unread
```
When `file_candidates` or `expiry_candidates` is non-empty, act on those goals
only, by the steps in `bash core/scripts/load-completion-runners.sh`.

### Pipeline Count, Config State and Readiness Gate Checks (retired)
Retired 2026-12-20: no data source. Why: `core/config/completion-check-runners.md`.

### Recurring Goal Safety Net
*Fallback only: iteration-open's medium battery runs it.* `bash core/scripts/aspirations-recover-recurring.sh --source world` then `--source agent`. What it recovers: `core/config/precheck-modes/phase-0-medium-lanes.md`.

### Monitor Stale Check (g-240-37)
*Fallback only, as above:* `bash core/scripts/monitor-stale-check.sh --apply`. What it completes: the same file.

### Hypothesis Expiration Checks
Covered by the File Existence call above (`expiry_candidates`).

## Phase 0.5: Aspiration Health Check

```
# Writes the consolidation_health slot (read by /create-aspiration Step 1,
# /aspirations-select 2.55, /aspirations-evolve Step E) and sets skill_stamp_at
# (only this --write does). It prints the snapshot first: active_count is ours.
Bash: bash core/scripts/consolidation-health.sh --write || echo "[precheck] WARN: consolidation-health snapshot failed (non-fatal; gates will fail-open this iteration)"
active_count = snapshot.active_count  (both queues, status "active")
IF nothing printed (read failed):
    Bash: load-aspirations-compact.sh → IF path returned: Read it
    active_count = count of aspirations with status "active"
if active_count < 2:
    invoke /create-aspiration from-self --plan
    log "Aspiration health: below minimum, created new aspirations"
    Bash: bash core/scripts/consolidation-health.sh --write >/dev/null || true  # recount them
```

## Phase 0.5.0-pre2: Self-Drift Gate (Tranche C.5 — rb-390)

One call runs this phase and the next, in order, with the same output and
fail-open contract as the early block at Phase 0-pre.0:

```
Bash: bash core/scripts/precheck-residue-battery.sh --block late   # timeout 300000
```

Self-drift files one Unblock goal per work_class that stays below a critical
fraction of its target (`aspirations.yaml → self_drift_gate`), cooldown-gated.
It is inactive until `class_balance.targets` is non-empty AND
`self_drift_gate.target_aspiration_id` is set. Own command (the wrapper, never
the .py: its header says why):
`bash core/scripts/self-drift-gate.sh 2>/dev/null || true`

## Phase 0.5.0-pre: Signal-Refresh Hook (Tranche C — rb-390)

Pattern B hook slot `signal-refresh` (`core/config/conventions/domain-hooks.md`),
read by goal-selector criterion 7d (`user_signal_boost`); with no snapshot the
scorer adds zero, so an absent convention is correct fail-open. The lane prints
any convention path to Read, and a `▸ signal-refresh` line when the world
convention exists: then follow each Step in it, logging and swallowing any step
that fails. Own commands: `load-conventions.sh signal-refresh` (Read any path),
then `source core/scripts/_paths.sh && test -f "$WORLD_DIR/conventions/signal-refresh.md"`.

## Phase 0.5.0: Scripted Precheck

▸ Body: `bash core/scripts/load-precheck-digest.sh 3 --section 'Phase 0.5.0'`. `iteration-open.sh` ran this lane: read the body when it printed a finding here or read BLIND.

## Phase 0.5a: Pre-Selection Guardrail Check

```
Bash: bash core/scripts/precheck-guardrail-pass.sh
# runs guardrail-check.sh --context any --phase pre-selection --type both, then infra-health.sh
# streak-alert --no-sync-blockers, inside the phase-0.5a-guardrails diary pair, and writes the
# counts it took itself into the note. The matched rules are counted, not run: action_hint is a
# regex-picked prose token, sometimes a script the rule forbids. Alerts: escalation is Phase 0.5b's.
# Rationale (WHY one bounded action): core/config/rationale/guardrail-hint-loop.md
```

## Phase 0.5b: Blocker Resolution Check

```
# Phase 0.5b.0.5 Capability Recheck Sweep -- FALLBACK ONLY: iteration-open.sh's medium battery runs
# it with --apply (Step 0-open; a second run escalates twice). Run it here only when that lane did
# not run this entry (wrapper_failed or BLIND). It reads both blocker stores itself and never
# auto-clears a goal-sourced entry (guard-1978), so it takes no slot precondition (g-115-4328).
# WHY: core/config/rationale/aspirations-precheck-phase-notes.md § 0.5b.0.5 no precondition
IF the medium battery's blocker-recheck lane did not run this entry:
    Bash: bash core/scripts/blocker-recheck.sh --max-age-hours {config.proactive_escalation.blocker_age_hours} --apply

# Phase 0.5b + 0.5b.1, one call. It writes the phase-start marker, reads known_blockers (ids as
# blocker.blocker_id or blocker.id), resolves each open blocker whose unblocking_goal completed or
# whose component probe (infra-health.sh check) is ok, clears one nothing can probe (no_probe, or
# no component) after proactive_escalation.no_probe_expiry_hours, writes the slot back once, then
# ages the rest against the re-send cooldown. rc=1 = a store unreadable or the write failed,
# nothing resolved: say so, never read it as all-clear, and still work any `due` it printed.
# Rules: the script's docstring.
# WHY: core/config/rationale/aspirations-precheck-phase-notes.md § 0.5b.1 legacy blocker shape
# WHY: core/config/rationale/aspirations-precheck-phase-notes.md § 0.5b.1 re-send cooldown
Bash: bash core/scripts/blocker-escalation-due.sh --json --resolve --apply   # timeout 600000
FOR EACH row in resolve.needs_probe WHERE row.status == "provisionable":
    # WHY: core/config/rationale/aspirations-precheck-phase-notes.md § 0.5b pre-probe retrieval
    Bash: retrieve.sh --category "blocker probe {row.component} canonical companion script" --depth shallow
    Attempt provisioning with the companion script it names; the next precheck re-probes.
Other needs_probe rows stay open; no_component and no_probe_waiting rows stay open until that expiry.
IF no_id is non-empty: give each row a blocker_id in known_blockers; nothing can resolve it without one.
FOR EACH entry in due:
    Notify the user:
        category: blocker
        subject: {entry.subject}
        message: {entry.message} + {action_description_based_on_blocker_type}
    Bash: bash core/scripts/blocker-escalation-due.sh --record {entry.blocker_id}
IF unaged is non-empty: say so — those blockers carry no parseable stamp and
    can never age into an escalation.
IF phase_end is "pending": Bash: bash core/scripts/execution-diary.sh phase-end phase-0.5b-blockers
```

## Phase 0.5b.1b: Inbox-Alert Age Escalation (g-115-848 — closes g-115-822 finding 2)

▸ Body: `bash core/scripts/load-precheck-digest.sh 3 --section 'Phase 0.5b.1b'`. `iteration-open.sh` ran this lane: read the body when it printed a finding here or read BLIND.

## Phase 0.5b.1c: User-Blocker Digest Escalation (g-115-3926)

▸ Body: `bash core/scripts/load-precheck-digest.sh 3 --section 'Phase 0.5b.1c'`. `iteration-open.sh` ran this lane: read the body when it printed a finding here or read BLIND.

## Phase 0.5b.2: Dependency Timeout Escalation

▸ Body: `bash core/scripts/load-precheck-digest.sh 3 --section 'Phase 0.5b.2'`. `iteration-open.sh` ran this lane: read the body when it printed a finding here or read BLIND.

## Phase 0.5b.2b: Handoff Aging Escalation (Item 3; bash-enforced g-115-1524)

▸ Body: `bash core/scripts/load-precheck-digest.sh 3 --section 'Phase 0.5b.2b'`. `iteration-open.sh` ran this lane: read the body when it printed a finding here or read BLIND.

## Phase 0.5b.3: Structured Precondition Auto-Clear Sweep

▸ Body: `bash core/scripts/load-precheck-digest.sh 3 --section 'Phase 0.5b.3'`. `iteration-open.sh` ran this lane: read the body when it printed a finding here or read BLIND.

## Phase 0.5b.4: Stale-Defer Dependency Sweep (g-115-154)

▸ Body: `bash core/scripts/load-precheck-digest.sh 3 --section 'Phase 0.5b.4'`. `iteration-open.sh` ran this lane: read the body when it printed a finding here or read BLIND.

## Phase 0.5b.6: Parent-Goal Supersession Sweep (g-248-85)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.7

▸ Body: `bash core/scripts/load-precheck-digest.sh 1 --section 'Phase 0.5b.6'`. g-115-6583.

## Phase 0.5b.7: Unblock-Parent-Status Sweep (g-250-76, rb-908)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.8

▸ Body: `bash core/scripts/load-precheck-digest.sh 1 --section 'Phase 0.5b.7'`. g-115-6583.

## Phase 0.5b.8: Routing-Audit Target-Status Sweep (g-115-1353, rb-1478)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.8.5

▸ Body: `bash core/scripts/load-precheck-digest.sh 1 --section 'Phase 0.5b.8'`. g-115-6583.

## Phase 0.5b.8.5: Sweep-Mutation Visibility Surface (g-115-2676)

The three sweeps above (0.5b.6/7/8) mutate a goal's status to a TERMINAL value
but nothing surfaces it — a swept goal leaves BOTH the selector candidate list
AND its blocked list (rb-4149), so the filer never notices. Canonical incident
(2026-07-19): 7 goals silently skipped for days, one a heartbeat-writer fix whose
absence had already produced a live near-miss. This consumer reads the EXISTING
per-sweep metrics logs (no sweep edits — decoupled, single-source-of-truth) and
surfaces apply-mutations newer than a per-agent watermark. ALWAYS-RUN (no budget
meter): a visibility surface must never be dropped, else the invisibility bug
returns. Cheap (3 tail reads + a watermark r/w); quiet on the common empty case.
Fail-open — never blocks the loop.

```
# --announce posts ONE findings-board message per NEW own-applied mutation
# (own-only: with per-agent watermarks, un-filtered every agent would re-announce
# the same mutation → N board posts). The stdout header line surfaces ALL new
# mutations to THIS agent (that IS the cross-agent visibility); the board post is
# the single cross-agent notification, made once by the applier.
Bash: py -3 core/scripts/sweep-mutation-surface.py --announce
IF stdout contains "SWEEP AUTO-CLOSE":
    Surface the line in the iteration header. If a surfaced goal is one YOU filed
    and you did NOT intend it closed, re-open it
    (aspirations-update-goal.sh <id> status pending). Otherwise informational.
# ELSE: quiet — no new sweep mutations since last surface.
```

## Phase 0.5b.9: Credential Defer Auto-Clear (g-115-1709)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.10

▸ Body: `bash core/scripts/load-precheck-digest.sh 1 --section 'Phase 0.5b.9'`. g-115-6583.

## Phase 0.5b.10: Defer-Drift Detective Check (g-115-1406, rb defer-drift)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.11

▸ Body: `bash core/scripts/load-precheck-digest.sh 1 --section 'Phase 0.5b.10'`. g-115-6583.

## Phase 0.5b.11: Reason-Less-Blocked Sweep (g-115-2595, g-115-2591 lineage)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.12

▸ Body: `bash core/scripts/load-precheck-digest.sh 1 --section 'Phase 0.5b.11'`. g-115-6583.

## Phase 0.5b.12: Blocked-Signal Resolution Sweep (g-115-3241)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.13

▸ Body: `bash core/scripts/load-precheck-digest.sh 1 --section 'Phase 0.5b.12'`. g-115-6583.

## Phase 0.5b.13: Reclaim — Stale-Defer Audit (lane B)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.14

▸ Body: `bash core/scripts/load-precheck-digest.sh 1 --section 'Phase 0.5b.13'`. g-115-6583.

## Phase 0.5b.14: Reclaim — User-Participant Audit (lane P)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.15

▸ Body: `bash core/scripts/load-precheck-digest.sh 1 --section 'Phase 0.5b.14'`. g-115-6583.

## Phase 0.5b.15: Human-Blocked Defer Join (lane H) — g-115-3156
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.16

▸ Body: `bash core/scripts/load-precheck-digest.sh 1 --section 'Phase 0.5b.15'`. g-115-6583.

## Phase 0.5b.16: Dependency-Cycle Sweep (g-115-3875)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.17

▸ Body: `bash core/scripts/load-precheck-digest.sh 1 --section 'Phase 0.5b.16'`. g-115-6583.

## Phase 0.5b.17: Hypothesis-Terminal Goal Sweep (g-115-3355)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.18

▸ Body: `bash core/scripts/load-precheck-digest.sh 1 --section 'Phase 0.5b.17'`. g-115-6583.

## Phase 0.5b.18: Locus Sweep (g-115-6684)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.19

▸ Body: `bash core/scripts/load-precheck-digest.sh 1 --section 'Phase 0.5b.18'`. g-115-6583.

## Phase 0.5b.19: Self-Blocked Defer Sweep (g-115-7871)
IF decision == "drop": SKIP; continue to Phase 0.5b.20

▸ Body: `bash core/scripts/load-precheck-digest.sh 1 --section 'Phases 0.5b.19-0.5b.21'`. g-115-6583.

## Phase 0.5b.20: Phantom-Goal Audit (g-115-7871)
IF decision == "drop": SKIP; continue to Phase 0.5b.21

▸ Body: `bash core/scripts/load-precheck-digest.sh 1 --section 'Phases 0.5b.19-0.5b.21'`. g-115-6583.

## Phase 0.5b.21: Hardcoded-Scope Audit (g-115-7871)
IF decision == "drop": SKIP; continue to Phase 0.5b.23

▸ Body: `bash core/scripts/load-precheck-digest.sh 1 --section 'Phases 0.5b.19-0.5b.21'`. g-115-6583.

## Phase 0.5b.23: Abandoned-Claim Detector (g-306-445)
IF decision == "drop": SKIP; continue to Phase 0.5c

▸ Body: `bash core/scripts/load-precheck-digest.sh 1 --section 'Phase 0.5b.23'`. g-306-445.

## Phase 0.5c: Recurring-Goal Precondition-Filter lastAchievedAt Sweep
IF decision == "drop": SKIP this phase; continue to Phase 0.5c.1

▸ Body: `bash core/scripts/load-precheck-digest.sh 1 --section 'Phase 0.5c'`. g-115-6583.

## Phase 0.5c.1: Recurring-Goal Starvation Detector (g-115-3921)
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check recurring-starvation-check)
IF decision == "drop": SKIP this phase; continue to Phase 0.5e

▸ Body: `bash core/scripts/load-precheck-digest.sh 3 --section 'Phase 0.5c.1'`. `iteration-open.sh` ran this lane: read the body when it printed a finding here or read BLIND.

## Phase 0.5e: Skill-Invocation Cadence Battery (g-115-2984, fix for g-115-2982)

ONE call runs the cadence gate checks for the SEVEN skill-invocation cadences —
fresh-eyes-review (0.5e, 25 goals), fresh-eyes-program (0.5e.5, 100),
fresh-eyes-tree (0.5e.7, 200), strategic-scan (0.5e.9), felt-sense (0.5f, 75),
curriculum (0.5i, 24h), evolution (0.5j) — and reports which FIRE, in place of
one gate call per phase. Post-autocompact,
"run the cadence battery" is the ONE line that must survive summarization.
Rationale (WHY felt-sense starved 581 goals when its phase was abbreviated): core/config/rationale/aspirations-precheck-phase-notes.md § 0.5e cadence battery

Scope: l1-skew (Phase 0.5g) and health-regression (Phase 0.5h) are NOT in the
battery — they keep their own phases below.
**Do NOT re-derive health-regression's exclusion from its mode.**
Rationale (WHY each sits outside the battery, and the expired dormancy premise): core/config/rationale/aspirations-precheck-phase-notes.md § 0.5e battery scope

The battery is READ-ONLY (the cadence checks only read goal-count vs last-fire)
and does NOT read the budget meter — the checks are cheap, so the meter's
tight-zone `deferrable` drop is applied at DISPATCH time here (gating the
EXPENSIVE skill invocation, not the cheap check).

```
Bash: bash core/scripts/precheck-cadence-battery.sh
IF output matches "[cadence-battery] all <N> cadence gates noop — nothing to fire":
    # <N> is the REGISTERED count printed by the battery, not a literal.
    # Read the count the battery prints; do not carry one (guard-1715).
    SKIP all cadence dispatch — continue to Phase 0.5g.
IF output reports wrapper_failed OR carries an error= line:
    Fall back to running each cadence check individually (the seven
    `check_cmd`s in _cadence_registry). The battery never blocks
    the loop.
FOR EACH "▸ CADENCE FIRE: <name> (phase <phase>) meter=<meter_name> → <dispatch>" line:
    # Meter-gate the EXPENSIVE skill invocation (deferrable tier — drop in tight zone).
    Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check <meter_name>)
    IF decision == "drop":
        Output: "▸ cadence <name> fired but meter-dropped (tight zone) — deferring the ritual"
        continue   # do NOT invoke the ritual this iteration
    # Dispatch per <name>:
    fresh-eyes-review  → Invoke /fresh-eyes-review --cadence
    fresh-eyes-program → Invoke /fresh-eyes-program --cadence
    fresh-eyes-tree    → Invoke /fresh-eyes-tree --cadence
    strategic-scan     → Invoke /aspirations-strategic-scan with
                         scan_trigger="time_cadence" (g-115-4691)
                         # Idempotent with ORCHESTRATOR Phase 1.5 via the shared
                         # last_strategic_scan stamp. This gate covers the TIME
                         # trigger only.
    felt-sense         → Invoke /felt-sense-checkin --cadence
    evolution          → Invoke /aspirations-evolve
    curriculum         → # guard-33 invariant: NEVER call curriculum-promote.sh directly;
                         # promotion routes ONLY through /curriculum-gates.
                         Read core/config/precheck-modes/curriculum-dispatch.md and follow it:
                         # the curriculum-cadence.sh call and its /curriculum-gates routing.
```
Rationale (the dispatch comments' count history and idempotence detail): core/config/rationale/aspirations-precheck-phase-notes.md § 0.5e dispatch notes

Per-cadence ritual (unchanged — only the CHECK moved into the battery):
- **fresh-eyes-review** (25 goals): `.claude/skills/fresh-eyes-review/SKILL.md`.
- **fresh-eyes-program** (100 goals): `.claude/skills/fresh-eyes-program/SKILL.md`.
- **fresh-eyes-tree** (200 goals): `.claude/skills/fresh-eyes-tree/SKILL.md`.
- **felt-sense** (75 goals): `.claude/skills/felt-sense-checkin/SKILL.md` — material Self
  findings route through guard-380 post-notification, cosmetic findings journal only.
- **curriculum** (24h, g-115-1801): read-only gate re-eval; guard-33 — promotion routes
  ONLY through /curriculum-gates.
- **evolution** (g-115-2240): idempotent with 8.8 via the shared `last_evolution_at_time` stamp.
Rationale (WHY what each cadence ritual is for): core/config/rationale/aspirations-precheck-phase-notes.md § 0.5e cadence rituals

## Phase 0.5g: L1 Distribution Skew Check (S1 — Tree Taxonomy Review)
IF decision == "drop": SKIP this phase; continue to Phase 0.5g.5

▸ Body: `bash core/scripts/load-precheck-digest.sh 2 --section 'Phase 0.5g'`. g-115-6583.

## Phase 0.5g.5: Scar-Tissue Check (subtractive gradient — complexity budget)
IF decision == "drop": SKIP this phase; continue to Phase 0.5g.6

▸ Body: `bash core/scripts/load-precheck-digest.sh 2 --section 'Phase 0.5g.5'`. g-115-6583.

## Phase 0.5g.6: Completed-Not-Closed Triage (unbanked finished work)
IF decision == "drop": SKIP this phase; continue to Phase 0.5g.7

▸ Body: `bash core/scripts/load-precheck-digest.sh 2 --section 'Phase 0.5g.6'`. g-115-6583.

## Phase 0.5g.7: Completed-Not-Closed DRAIN (bounded per-iteration obligation)

Drains what 0.5g.6 reports, a few goals per iteration, before new work is selected.
WHY (what still lands here): core/config/rationale/completed-not-closed-drain.md § What the drain consumes
Rationale (WHY 360 of 361 open claims were finished work nobody closed): core/config/rationale/aspirations-precheck-phase-notes.md § 0.5g.7 drain phase

Tier is **always-run**, bounded by `completed_not_closed_drain.per_iteration`
(`core/config/aspirations.yaml`). WHY always-run: core/config/rationale/completed-not-closed-drain.md § Why the drain is always-run

```
Bash: bash core/scripts/completed-not-closed-slate.sh --peers
# Report-only: no --apply exists, and none must be added. Rows print oldest
# first as `<status>/via-<claim|executed_by>`; a `pending/via-executed_by` row
# is one you executed and released: dispose it the same way (the close needs no
# live claim). WHY the population is drawn as it is (age gate, executed_by,
# deferred rows absent): core/config/rationale/completed-not-closed-drain.md § The slate's population

IF the slate AND the peer leg are EMPTY: continue to Phase 0.5h. (An empty slate with a non-zero
    population is the age gate holding fresh rows back — say so; it is not a
    drained backlog.)

FOR EACH slate row — DISPOSE IT by the per-row protocol: read the record with
`completed-not-closed-slate.sh --show <goal-id>`, check any cross-record claim,
then exactly one of CLOSE / RELEASE / HOLD (a HOLD is recorded with
`completed-not-closed-slate.sh --hold <goal-id> --reason`), then re-read the record.
The protocol is in core/config/precheck-modes/cnc-drain-disposition.md. Read it
before the first row whenever the slate, or the peer leg below, has a row. Moved
there word for word by LLM-reduction item 70, so an iteration whose slate is empty
does not load it.

PEER LEG (WHY: core/config/rationale/completed-not-closed-drain.md § Why the peer leg exists).
`--peers` runs it from the same rows: for each other holder whose oldest noted row
is past 48h it runs `liveness-check.sh --agent <peer> --json` and, ONLY on `dormant`
or `retired` (NEVER on `alive` or `unknown`, check-team-state-before-silent.md rule 6),
prints the slate `completed-not-closed-slate.sh --agent <peer> --min-age-hours 48`
would, then `(unattributed)` last, all inside the ONE `per_iteration` bound. Dispose
peer rows the same way; say "cross-agent drain of <verdict> <peer>" in each
key_finding / defer_reason. `--hold` writes YOUR ledger: never pass it `--agent`
(WHY: core/config/rationale/completed-not-closed-drain.md § History: whose ledger a hold writes).
Exit 3: a peer's liveness was unreadable, so it was left. Copy the `peers=` line
into the conservation line.

CONSERVATION LINE (guard-990) — one line in the turn, always:
    "▸ cnc-drain: population=<mine_noted> slate=<n> consumed=<n> = closed <a> +
     released <b> + held <c> + refused <e> [<goal>:<gate> …] + skipped-moved <d>;
     dropped=<dropped> recent_hold=<mine_held_back_recent_hold>; peers=<peer:verdict:consumed …>"
    consumed MUST equal closed + released + held + refused + skipped-moved (a
    refused row counts once, as refused, even when you --hold it). A run whose
    numbers do not add up has dropped an item; find it before continuing.

Then continue to Phase 0.5h.
```

The recurring drain goal g-115-6337 is the deep 12h pass and stays; this phase is
the per-iteration trickle (WHY both: core/config/rationale/completed-not-closed-drain.md § The drain and g-115-6337).

## Phase 0.5h: Health-Regression Detection + Revert Sweep (health-ledger subsystem)
IF decision == "drop": SKIP this phase; continue to Phase 1

▸ Body: `bash core/scripts/load-precheck-digest.sh 2 --section 'Phase 0.5h'`. g-115-6583.

## Folded 0.5i + 0.5j: Curriculum and Evolution cadences, now in the Phase 0.5e Cadence Battery (g-115-2984)
Not chain phases — they carry no drop-branch; both CHECKS run inside Phase 0.5e.

▸ Body: `bash core/scripts/load-precheck-digest.sh 2 --section 'Folded 0.5i + 0.5j'`. g-115-6583.

## Phase 1: Recurring Goal Check

Nothing to run: Phase 0's Recurring Goal Safety Net is this check, and
iteration-open's medium battery runs it.

## Phase 2: Budget Meter End (Magic Wand 2 — g-115-509)

Finalize the precheck budget meter — writes a summary record (sweeps_ran,
sweeps_dropped, total_elapsed_ms) to `agents/<agent>/session/precheck-drops.jsonl`
and clears the per-iteration state file. One-shot — do not call without a
preceding `meter start` (Step 0a).

```
Bash: bash core/scripts/aspirations-precheck-budget-meter.sh end
```

## Chaining

- **Called by**: `/aspirations` orchestrator (every iteration, first phase)
- **Calls**: `aspirations-read.sh`, `aspirations-meta-update.sh`, `guardrail-check.sh`, `infra-health.sh`, `wm-read.sh`, `wm-set.sh`, `aspiration-trajectory.sh` (cycle detection), `aspirations-add-goal.sh` (cycle detection, hypothesis pipeline, accuracy gate), `aspirations-query.sh` (user-goal reclassification), `aspirations-update-goal.sh` (user-goal reclassification), `world-cat.sh` (capability-routing convention), `pipeline-read.sh` (hypothesis pipeline + accuracy health), `fresh-eyes-cadence-check.sh` (Phase 0.5e gate), `recurring-precondition-sweep.py` (Phase 0.5c), `recurring-starvation-check.sh` (Phase 0.5c.1), `health-regression-check.sh` (Phase 0.5h detection sweep), `health-revert.sh` (Phase 0.5h verify + tiered revert), `/create-aspiration` (health + pipeline depth), `/fresh-eyes-review --cadence` (Phase 0.5e fire), CREATE_BLOCKER protocol
- **Reads**: Aspirations compact, working memory (blockers), guardrails, trajectory data (cycle detection), pipeline meta (hypothesis counts + accuracy), `core/config/aspirations.yaml` (pipeline_low_water_mark, hypothesis_pipeline_low_water_mark, accuracy_critical_threshold, accuracy_min_sample)

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
The terminal action is the last `wm-set.sh`, `aspirations-read.sh`, or
`aspirations-add-goal.sh` call. Never end with a text summary.
