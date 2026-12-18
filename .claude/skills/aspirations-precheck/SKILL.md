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

**Deferrable phase BODIES live in a digest** (g-115-6583), and so do the bodies of
the always-run and medium lanes the entry battery runs and of the seven sentinel
consumers (0-pre..0-pre6): the skill loads for its residue, so those rode along
unread. The table above is the index and carries each lane's exact Invocation, so
the common path needs no load. Load the digest when a lane printed a finding, read
BLIND, or a sentinel was set, for its full body — the action, measured markers,
parse-shape warnings, incident traces:

```
Bash: bash core/scripts/load-precheck-digest.sh → IF path returned: Read it
```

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
| 0.5.0 | precheck-eval | medium | `bash core/scripts/precheck-eval.sh run-all --apply` (subcommand REQUIRED; bare call exits 2) |
| 0.5b.0.5 | blocker-recheck | medium | `bash core/scripts/blocker-recheck.sh --max-age-hours <config.proactive_escalation.blocker_age_hours> --apply` |
| 0.5b.1b | inbox-alert-age-check | always-run | dispatched by `bash core/scripts/precheck-always-run-battery.sh --apply` (Phase 0-pre.0e) → this file's Phase 0.5b.1b section; standalone fallback `bash core/scripts/inbox-alert-age-check.sh --apply` |
| 0.5b.1c | user-blocker-escalation-check | always-run | same battery → Phase 0.5b.1c section; standalone fallback `bash core/scripts/user-blocker-escalation-check.sh --apply` |
| 0.5b.2 | dependency-timeout-check | always-run | same battery → Phase 0.5b.2 section; standalone fallback `bash core/scripts/dependency-timeout-check.sh --apply` |
| 0.5b.1d | directive-mix-check | always-run | dispatched by the ALWAYS-RUN battery (Phase 0-pre.0e); standalone fallback `bash core/scripts/directive-mix-check.sh`. Read-only, no --apply. Surfaces directive-vs-actual close mix; finding is `on_directive_ok=false`. OBSERVABILITY ONLY — never a selection override (scorer sovereignty; rb-5003 surfacing != eliciting) |
| 0.5b.1e | inbound-drain | always-run | dispatched by the ALWAYS-RUN battery (Phase 0-pre.0e); standalone fallback `bash core/scripts/inbound-drain-run.sh --apply --json`. Audited entry point for the `inbound-drain` Pattern B executable hook slot; reports `no-slot` / `not-a-vessel`, never a bare 0 |
| 0.5b.1f | pending-questions-migrate | always-run | dispatched by the ALWAYS-RUN battery; standalone `bash core/scripts/pending-questions-migrate.sh --apply`. Files this agent's legacy open questions as goals; finds are `filed`, `left_behind` |
| 0.5b.1g | booked-run | always-run | ALWAYS-RUN battery; standalone `bash core/scripts/booked-run.sh tick --apply --json`. `failed` or `stuck`: `core/config/conventions/booked-run.md` |
| 0.5b.2b | handoff-aging-check | always-run | same battery → Phase 0.5b.2b section; standalone fallback `bash core/scripts/handoff-aging-check.sh --apply` |
| 0.5b.2c | board-ask-age-check | always-run | dispatched by the ALWAYS-RUN battery (Phase 0-pre.0e); standalone fallback `bash core/scripts/board-ask-age-check.sh --apply`. `own_aging_count`: dispose via `board-triage.sh scan`; `takeover_eligible_count`: `board-triage.sh take --msg-id <id>` (`load-conventions.sh board`, § Board Triage) |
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
| 0.5g.7 | completed-not-closed-drain | always-run | dispatched by the ALWAYS-RUN battery (Phase 0-pre.0e; named in full because the nearest preceding rows are the CADENCE battery's) → Phase 0.5g.7, which RE-RUNS `bash core/scripts/completed-not-closed-slate.sh` for the ROWS — the battery reports `slate=N`, a count. Sweep name ≠ script name |
| 0.5g.8 | world-script-crlf-check | always-run | dispatched by the ALWAYS-RUN battery (Phase 0-pre.0e); standalone fallback `bash core/scripts/world-script-crlf-check.sh`. Report-only, no --apply. WHY in the script docstring (g-115-7288) |
| 0.5g.9 | close-phase-skip-check | always-run | dispatched by the ALWAYS-RUN battery (Phase 0-pre.0e); standalone fallback `bash core/scripts/close-phase-skip-check.sh`. Report-only, no --apply. n/a on a worker (state-update is reducer-only). WHY in the script docstring (g-115-8219) |
| 0.5g.10 | tree-write-conflict-check | always-run | dispatched by the ALWAYS-RUN battery (Phase 0-pre.0e), which marks the rows seen as it counts them (a re-run reports 0): read them in the agent's `session/tree-write-conflicts.jsonl` (newest `new_diverged` lines), re-Read each node, and file an Investigate goal only if text is missing. Standalone `bash core/scripts/tree-write-conflict-check.sh --apply`. WHY in the script docstring (g-115-3730) |
| 0.5h | health-regression-cadence | deferrable | `bash core/scripts/health-regression-check.sh --json` (then Phase 0.5h verify/revert steps on a trip) |
| 0.5i | curriculum-cadence | deferrable | same cadence battery |
| 0.5j | evolution-cadence | deferrable | same cadence battery |
| 0.5k.1 | check-stderr-json-merge | deferrable | `py -3 core/scripts/check-stderr-json-merge.py` |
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
| 0.5k.21 | domain-term-ratchet | deferrable | `bash core/scripts/domain-term-ratchet.sh` (.sh REQUIRED; ~90s). Registry-derived peer ids present in core but NOT blocklisted. Scoped to `environments/id` ON PURPOSE — the whole-census figure (~1358) is ~89% conventions-heading prose and must never be ratcheted. A census yielding ZERO registry ids reports `skipped` and leaves the baseline alone (g-115-10049) |
| 0.5k.22 | domain-leak-marker-ratchet | deferrable | `bash core/scripts/domain-leak-marker-ratchet.sh` (.sh REQUIRED; ~2s). Tracked files carrying the border-wall opt-out marker. REGRESSED = a new opt-out: fix the leak, never hand-raise the baseline (g-115-10050) |
| 0.5k.23 | domain-leak-hostname-ratchet | deferrable | `bash core/scripts/domain-leak-hostname-ratchet.sh` (.sh REQUIRED; ~12s). Box-hostname hit lines in the seed-shipped files. REGRESSED = a new hostname in a rule, script, convention or config: genericize it, never hand-raise the baseline |

**0.5k recheck disposal (g-115-11721) — a 0.5k detector (any 0.5k lane) re-fired on a finding whose owner goal is OPEN and UNCLAIMED:** do NOT compose a new reading paragraph. Re-derive the number yourself, then append ONE short line to the owner's `progress_note` via `goal-field-append.sh` (its sentinel caps it at one line per agent per day):

```
Bash: goal-field-append.sh --source <src> <owner-goal-id> progress_note recheck-<agent>-<YYYYMMDD> "<lane> re-fired [recheck:<agent> <YYYY-MM-DD>]: <one clause — what re-fired, nothing new or the delta>"  # text opens with a word: a leading [ is refused on an empty note (guard-6075)
```

The marker line is the selection signal: once ≥2 DISTINCT agents carry a `[recheck:...]` line within 7 days while the owner stays unclaimed, the owned-redetection floor hoists a PENDING owner to the top slot and emits a banner. The floor reads pending goals only: a CANDIDATE owner leads the groomer's bite, and its non-HIGH promote passes the pressure cap (`--necessity` still required; g-115-12442). (0.5k lanes have no `## Phase` header: the table row IS the phase.)

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5k) — `bash core/scripts/load-precheck-digest.sh`. g-115-11721.

Drop semantics — the meter ONLY drops sweeps when:
1. `tier == always-run` → never drop
2. `zone == tight` AND `tier ∈ zone_drop_rules.tight` (default `[deferrable]`) AND no `--zone-exempt`

Fail-open: any meter error returns `run`. The meter is velocity optimization,
not safety gating — never block the loop on a meter bug.

**Cadence-battery note (g-115-2984):** the seven `*-cadence` sweeps for the
skill-invocation cadences — `fresh-eyes-cadence`, `fresh-eyes-program-cadence`,
`fresh-eyes-tree-cadence`, `strategic-scan-cadence`, `felt-sense-cadence`,
`curriculum-cadence`, `evolution-cadence` — are NO LONGER meter-checked
per-phase. (`strategic-scan-cadence` joined 2026-08-02, g-115-4691 — it never
had a per-phase meter check to lose: its consumer phase is ORCHESTRATOR Phase
1.5, and nothing in bash read its stamp at all.) Their CHECKS run
unconditionally inside the ONE **Phase 0.5e Cadence Battery** (cheap + read-only,
so no meter gate on the check); the meter-check for each of these names happens
at DISPATCH time in the battery loop, gating the expensive ritual invocation.
Do NOT `meter check` them separately. `l1-skew-cadence` (0.5g),
`scar-tissue-cadence` (0.5g.5), `completed-not-closed-cadence` (0.5g.6), and
`health-regression-cadence` (0.5h) keep their
own per-phase meter checks — all three are SELF-ACTING or multi-step, so none fits
the battery's "gate -> exit 0 -> invoke one skill" shape.

## Inputs (from orchestrator)

- Aspirations compact data (loaded at loop entry or refreshed here)

## Outputs (to orchestrator)

- Compact aspirations refreshed in context
- Blockers updated in working memory
- Any auto-completed goals logged

## Phase 0-pre.0: Live Partner Snapshot

Read the live cross-agent snapshot once per iteration (cheap — single YAML
read with file lock). Surface partner.in_flight in the iteration header
so the LLM sees it before any reasoning about partner state.
See `core/config/conventions/coordination.md` "in_flight Field".

```
Bash: team-state-read.sh --json
partner = read agent_status.<partner-name>  # bravo if MIND_AGENT=alpha, vice versa
IF partner.in_flight is non-null:
    age_min = (now - partner.in_flight.claimed_at).total_seconds() / 60
    Output: "▸ Partner ({partner-name}): in_flight {partner.in_flight.goal_id} '{partner.in_flight.title[:40]}' phase={partner.in_flight.phase} ({age_min:.0f}m ago)"
ELSE IF partner.last_active:
    age_min = (now - partner.last_active).total_seconds() / 60
    Output: "▸ Partner ({partner-name}): no in_flight | last_active {age_min:.0f}m ago"

# Inbox-alert backlog surface (g-115-849). Read inbox_alert_backlog from the
# SAME team-state JSON already loaded above (no extra read). The domain inbox
# sweep writes it via core/scripts/inbox-backlog-update.py (null when zero);
# surface the aggregate queue depth so the iteration header shows how many
# alert-derived Unblock goals are waiting un-claimed. Complements the
# Phase 0.5b.1b age-escalation (single-alert notification) with a count.
backlog = team_state.get("inbox_alert_backlog")  # absent/None -> treat as null
IF backlog is a non-null dict AND backlog.get("count", 0) > 0:
    Output: "▸ inbox-alert-backlog={backlog.count} oldest={backlog.oldest_age_hours}h goal={backlog.oldest_goal_id}"
# ELSE: silent (null backlog or zero count)

# Stash partner snapshot in iteration context for downstream phases (select drops
# partner.in_flight.goal_id from candidates; execute Phase 4 re-reads for the
# claim-conflict gate — re-read keeps single source of truth even if partner
# transitioned between this read and the claim attempt).
```

## Phase 0-pre.0a: Partner-Belief Contradiction Check (g-306-29)

Theory-of-Mind contradiction-triggered forced reflection — the CONSUME-side
completion of the partner-belief loop (g-306-18 storage → g-306-28
write+consume). Right after the live partner snapshot above (which already
surfaced each partner's `current_focus`), compare that fresh observation against
the domain-belief THIS agent holds about each partner. On N CONSECUTIVE
contradicting observations (default 2 → no false-trigger on the FIRST), the held
belief is REVISED (confidence lowered, or superseded) and the surprise is
recorded. A belief only carries a checkable `domain` when fresh-eyes-review Phase
2.6c wrote it with `--domain`; free-form beliefs are skipped (conservative — the
source of the no-false-trigger guarantee for un-domained beliefs).

Single bash call — daemon read + pure compute (`_belief_contradiction.py`,
unit-tested) + conditional daemon write, all FAIL-OPEN (never blocks the loop).

```
Bash: bash core/scripts/belief-contradiction-check.sh
# Reads team-state agent_status.<agent>.{current_focus,beliefs} + the
# agent-private belief_contradiction_streaks WM slot, runs
# _belief_contradiction.process_all, and on a sustained contradiction lowers/
# supersedes the held belief via team-state-update + records the surprise to the
# evolution log. Prints a one-line summary ("clean" when no domain-belief
# contradiction exists). Tunables: BELIEF_CONTRADICTION_N (default 2),
# BELIEF_CONTRADICTION_MODE (lower|supersede, default lower). Self-limiting: a
# lowered belief decays below threshold and stops re-triggering, so the forced
# reflection fires once per sustained contradiction, not every iteration.
```

## Phase 0-pre.0b: Boredom Signal Surface (observability, no action)

Surfaces the routine-drift counters that Phase 4.1 of the aspirations loop
mutates (Blocks A/B/C of signal mutation — see
`core/config/aspirations-loop-digest.md` §Signal Mutation and
`core/config/rationale/signal-mutation.md`). The auto-deep flips still fire
in Phase 4.1 whether or not this display runs — this phase is pure
observability so the LLM sees its own pattern-matching risk BEFORE selecting
the next goal. Mirrors the bash-emitted one-line pattern of Phase 0-pre.0.

No state mutation. Fail-open: if `wm-read.sh loop_state` returns `null`
(first iteration, fresh session, or counters not yet seeded), skip the
display entirely.

```
Bash: wm-read.sh loop_state
Parse:
    # The on-disk sub-slot is `signals`, NOT `session_signals` — the orchestrator
    # renames it on restore (aspirations/SKILL.md: `session_signals = loop_state.signals`)
    # and every Python writer uses `signals`. Reading the restored NAME here returns
    # absent → every counter defaults to 0 → the `global >= 4` warning below can never
    # fire, silently, on every iteration. Measured 2026-07-29 (zeta): a literal read
    # returned productive_streak=0 while the slot held 43.
    global     = loop_state.signals.routine_streak_global            (int, default 0)
    per_goal   = loop_state.routine_streaks                          (dict, default {})
    total_rt   = loop_state.signals.routine_count_total              (int, default 0)
    # NOT goals_completed_this_session — that key EXISTS but is an INT (a counter),
    # so len() on it raises TypeError. The actual list is counted_goals_this_session.
    # (goals_completed is an int too, so it is not the fix either.) Measured 2026-07-29.
    completed  = loop_state.counted_goals_this_session               (list, default [])

IF loop_state is null OR (global == 0 AND no per_goal value > 0):
    SKIP — clean streak state, no signal to surface

# Build one-line summary:
top3       = sorted per_goal entries by value desc, keep value > 0, take 3
per_goal_s = ", ".join(f"{gid}={n}" for gid,n in top3) or "none"
ratio_s    = f"{total_rt}/{len(completed)} routine" if completed else f"{total_rt} routine"

IF global >= 4:
    # Near-threshold warning. global is capped in {0..4}: Block C flips
    # outcome->deep AT routine_streak_global_ceiling=5 and resets to 0
    # (recurring-loop-state-mutate.py), so the stored value never exceeds 4
    # and global==4 means the NEXT routine close auto-deep-flips.
    # Bravo's complaint (2026-04-23): "When 7 routines stack up, I start
    # pattern-matching rather than reasoning." This surface makes the
    # counter visible BEFORE the flip, not silently after.
    Output: "▸ ⚠ BOREDOM: routine_streak_global={global} (auto-deep at 5) | per-goal: {per_goal_s} | session: {ratio_s} — pattern-matching risk, deepen reasoning on next selection"
ELSE:
    # Informational only — streak exists but below near-threshold.
    Output: "▸ Boredom: routine_streak_global={global} (auto-deep at 5) | per-goal: {per_goal_s} | session: {ratio_s}"
```

## Phase 0-pre.0c: Stash Carryover Probe (g-115-1133)

Cheap per-iteration observability surface in the same cluster as Phase 0-pre.0
(partner snapshot) and 0-pre.0b (boredom). Surfaces non-empty `git stash`
entries, which are invisible to `git status` and therefore an undetectable
cross-session/cross-agent working-tree carryover risk. Origin incident
(g-115-1127): an externally-created stash (92543f81 at 12:15) silently shelved
~10 min of alpha-LLM working-tree work before manual recovery via
`git checkout 92543f81 -- <files>`. Defense-in-depth observability, NOT a gate
— it never blocks, defers, or mutates state; it only warns.

No state mutation. Fail-open: any git error (no repo, detached state) is
swallowed — never blocks the loop. Quiet on the common empty case.

```
# Single local git read (sub-second; reads .git/refs/stash).
Bash: git stash list 2>/dev/null
IF output is non-empty:
    count  = number of stash entries (lines)
    first5 = first 5 entries
    Output: "▸ ⚠ STASH CARRYOVER: {count} non-empty git stash(es) — invisible to `git status`, possible cross-session/cross-agent working-tree carryover. First {min(5,count)}:"
    FOR EACH entry in first5: Output: "    {entry}"
    Output: "    Recover via `git stash show -p stash@{N}` then `git stash pop`, or `git stash drop` once confirmed obsolete (g-115-1127)."
# ELSE: clean — emit nothing (quiet on the common empty case).
```

## Phase 0-pre.0c.5: Branch-Stall / Detached-HEAD Probe (g-115-8281)

Same cluster and same contract as 0-pre.0c above: report-only, quiet on clean,
never a gate. Two git states `git status` calls healthy — (a) **detached HEAD**,
and (b) **branch stall**, the current branch ahead of origin with the OLDEST
unpushed commit past the age threshold. Both are already COMPUTED and then
DISCARDED by iteration-push.sh (`detached HEAD or no branch — skip`, soft_exit 0;
and AGE_MIN, spent only on the push throttle and a depth>=25 alarm), which is how
a detached HEAD ran 25h / 19 commits with the health composite reading 0.9659
(g-115-8145). Rationale, thresholds and the uncovered third shape: the script
header. Controls: `core/scripts/tests/test_branch_stall_probe.py`.

```
Bash: bash core/scripts/branch-stall-probe.sh
IF output is non-empty:
    Surface the ▸ line(s) verbatim and follow the recovery each one names —
    re-attach the branch, or read iteration-push's integrate/defer line.
# ELSE: clean — emit nothing (quiet on the common case).
# No state mutation. Fail-open: any git error is swallowed and the exit is
# ALWAYS 0, so it can never block the loop.
```

## Phase 0-pre.0d: Sentinel Battery (g-115-2303 — ONE call replaces the per-phase wm-reads)

The force-gate/pending sentinel gates below (Phases 0-pre..0-pre6) are
enumerated by ONE script call. The script owns the slot list
(`core/scripts/_sentinel_registry.py` — shared with `stale-sentinel-canary.py`,
single source of truth), so a REGISTERED phase can never silently fall out of the
protocol: post-autocompact, "run the battery" is the only line that must survive
summarization; the output re-derives the full battery. (Origin g-115-2302: a
reconstructed protocol carried 3 of 6 phases and a set sentinel sat unread for
3 iterations.) Adding a new sentinel gate = one registry entry + its consumer
phase section below.

REGISTERED is load-bearing (g-115-3678): the battery's N is its OWN registry, not
the set of consumer phases below. A present consumer phase and an absent registry
entry each look correct in isolation, and the count in the all-clear line is the
only place the mismatch shows. So: when adding a gate, the registry entry is not
bookkeeping that follows the real work — it IS what makes the gate exist. And when
reading the all-clear, read the COUNT, not just the word "all".
Rationale (WHY an unregistered consumer let the all-clear lie): core/config/rationale/aspirations-precheck-phase-notes.md § 0-pre.0d REGISTERED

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

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0-pre) — `bash core/scripts/load-precheck-digest.sh`. Read the body when the sentinel battery (Phase 0-pre.0d) printed this phase's sentinel, or failed.

## Phase 0-pre2: Experience Archival Gate (rb-428)

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0-pre2) — `bash core/scripts/load-precheck-digest.sh`. Read the body when the sentinel battery (Phase 0-pre.0d) printed this phase's sentinel, or failed.

## Phase 0-pre2.5: Evolution-Stub Finalize Gate (g-115-2180, rb-428 family)

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0-pre2.5) — `bash core/scripts/load-precheck-digest.sh`. Read the body when the sentinel battery (Phase 0-pre.0d) printed this phase's sentinel, or failed.

## Phase 0-pre3: Fresh-Eyes-Code Dispatch Gate (g-115-281)

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0-pre3) — `bash core/scripts/load-precheck-digest.sh`. Read the body when the sentinel battery (Phase 0-pre.0d) printed this phase's sentinel, or failed.

## Phase 0-pre4: Metric-Encoding Dispatch Gate (g-115-724, rb-917)

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0-pre4) — `bash core/scripts/load-precheck-digest.sh`. Read the body when the sentinel battery (Phase 0-pre.0d) printed this phase's sentinel, or failed.

## Phase 0-pre5: Pipeline-Reconcile Gate (rb-428 family)

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0-pre5) — `bash core/scripts/load-precheck-digest.sh`. Read the body when the sentinel battery (Phase 0-pre.0d) printed this phase's sentinel, or failed.

## Phase 0-pre6: Pre-Apply-Consult Drift Gate (g-115-2201)

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0-pre6) — `bash core/scripts/load-precheck-digest.sh`. Read the body when the sentinel battery (Phase 0-pre.0d) printed this phase's sentinel, or failed.

## Phase 0: Automated Completion Checks

Run completion check runners to auto-detect completed goals.

### File Existence Checks
For each goal with `verification.checks` containing `type: "file_check"`:
- If `goal.recurring`: skip
- If file exists at path: mark goal completed, log

### Pipeline Count Checks
For each goal referencing pipeline counts:
- If `goal.recurring`: skip
- `Bash: pipeline-read.sh --counts` — if threshold met: mark completed

### Config State Checks
For each goal referencing config fields:
- If `goal.recurring`: skip
- Read config file, check field value — if matches: mark completed

### Readiness Gate Checks
Check each readiness gate from `aspirations-read.sh --meta`.
`Bash: aspirations-meta-update.sh --source world readiness_gates '<JSON>'`

### Recurring Goal Safety Net
```
Bash: aspirations-recover-recurring.sh --source world
Bash: aspirations-recover-recurring.sh --source agent
```
Bash-enforced (g-001-160, rb-295): the script recovers both (a) `recurring=true
AND status=completed` and (b) shape-recurring corrupted goals (`recurring=false
AND status=completed AND interval_hours AND lastAchievedAt`). Idempotent — safe
to call every iteration. Prints JSON `{recovered: N, goals: [...]}`.

Previously an LLM-executed pseudocode step with archive-sweep as the only
bash backstop; drift across iterations let corrupted goals persist for days
(g-226-22 went 6 days before iter-51 of bravo session 51 caught it manually).
The bash command is now the primary path; the archive-sweep recovery branch
remains as a full-cycle fallback.

### Monitor Stale Check (g-240-37)
```
Bash: monitor-stale-check.sh --apply
```
Bash-enforced: for each pending/in-progress Monitor goal whose title contains
`proc-NNNNNNNNNN`, compares the embedded proc-ID against the current run_dir
reported by `processor-run.sh check-complete`. If the goal's ID is older AND
its age exceeds 48h, the script auto-completes it with `outcome_note:
superseded-by-newer-run`. Fails open: if processor-run.sh returns no run_dir
(fresh install, no completed runs yet), the sweep skips entirely. Prevents
Monitor goals from lingering as permanent pipeline debris after their target
runs complete.

### Hypothesis Expiration Checks
```
For each goal with hypothesis_id AND status pending/in-progress:
    if now > goal.resolves_by:
        mark status = "expired"
        move pipeline file to archived/
```

## Phase 0.5: Aspiration Health Check

```
Bash: load-aspirations-compact.sh → IF path returned: Read it
active_count = count of aspirations with status "active"
if active_count < 2:
    invoke /create-aspiration from-self --plan
    log "Aspiration health: below minimum, created new aspirations"

# Consolidation health snapshot — writes the consolidation_health WM slot
# consumed by /create-aspiration Step 1 (consolidation-gate), /aspirations-
# select Phase 2.55 (near-complete/stalled bias), and /aspirations-evolve
# Step E (gap-analysis refusal when portfolio fragmented). Before this
# write, all three readers fail-open on missing slot — gates were silently
# no-op. Fix: 2026-04-22 signal-lifecycle-gate finding.
# Stamp: only this --write sets skill_stamp_at; the stage never does.
# Fail-open: wrapper is pure computation + wm-set; errors log to stderr
# and do not block the loop.
Bash: bash core/scripts/consolidation-health.sh --write >/dev/null || echo "[precheck] WARN: consolidation-health snapshot failed (non-fatal; gates will fail-open this iteration)"
```

## Phase 0.5.0-pre2: Self-Drift Gate (Tranche C.5 — rb-390)

Escalation path for class_balance drift. When work_class distribution stays
below a critical fraction of its configured target, file an Unblock goal
forcing the agent to correct the mix or retune the target. Config:
`aspirations.yaml → self_drift_gate`. Natural-gated (SSOT, rb-395): inactive
until BOTH `class_balance.targets` is non-empty AND
`self_drift_gate.target_aspiration_id` is set. Fail-open: no targets, no
target aspiration, or insufficient iterations all exit 0 with no side
effects. Cooldown-gated so the same drift does not spawn goal after goal.

```
Bash: bash core/scripts/self-drift-gate.sh 2>/dev/null || true
# Reads wm.goals_completed_this_session + aspirations.yaml config.
# When fires: writes one Unblock goal per drifted work_class via
#   aspirations-add-goal.sh --source agent, posts a coordination board
#   status, logs to agents/<agent>/session/self-drift-log.jsonl for cooldown.
# Cheap — just fraction arithmetic. No external calls.
# MUST invoke the .sh wrapper — `bash self-drift-gate.py` parses the
# Python docstring as shell and silently no-ops under `|| true`.
```

## Phase 0.5.0-pre: Signal-Refresh Hook (Tranche C — rb-390)

Hook slot for domain-supplied signal refresh before goal selection. Consumed by
goal-selector.py criterion 7d (`user_signal_boost`) — when a fresh snapshot is
present the scorer picks up inbox replies, pending-question silence, directives;
when absent the scorer contributes zero. Fail-open at every layer — a missing
or broken hook does NOT block iteration entry.

Pattern B hook slot (`signal-refresh`). See
`core/config/conventions/domain-hooks.md`. Core names the slot, the world
convention (if it exists) names what to run.

```
Bash: load-conventions.sh signal-refresh → IF path returned: Read it
# Procedural convention — gate on file EXISTENCE, not load status.
Bash: source core/scripts/_paths.sh && test -f "$WORLD_DIR/conventions/signal-refresh.md" && echo "exists"
IF exists:
    Follow each Step in the convention.
    Any step that fails SHOULD be logged and swallowed — never abort precheck.
ELSE:
    # No domain signal-refresh convention exists (fresh agent). Nothing to do.
    # goal-selector's user_signal_boost dimension will see no snapshot and
    # contribute zero — correct fail-open behavior.
```

## Phase 0.5.0: Scripted Precheck

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5.0) — `bash core/scripts/load-precheck-digest.sh`. `iteration-open.sh` ran this lane: read the body when it printed a finding here or read BLIND.

## Phase 0.5a: Pre-Selection Guardrail Check

```
Bash: bash core/scripts/execution-diary.sh phase-start phase-0.5a-guardrails
Bash: matched=$(bash core/scripts/guardrail-check.sh --context any --phase pre-selection --type both 2>/dev/null)
# The matched rules are counted, not run: action_hint is a regex-picked prose token, sometimes a script the rule forbids.
# Rationale (WHY one bounded action): core/config/rationale/guardrail-hint-loop.md
Bash: bash core/scripts/infra-health.sh streak-alert --no-sync-blockers   # read-only; rc=1 = alerts, escalation is Phase 0.5b's
Bash: bash core/scripts/execution-diary.sh phase-end phase-0.5a-guardrails --note "0.5a matched=<matched_count> hints=<with action_hint> hints_run=0 alerts=<alert_count>"
```

## Phase 0.5b: Blocker Resolution Check

```
Bash: bash core/scripts/execution-diary.sh phase-start phase-0.5b-blockers
Bash: wm-read.sh known_blockers --json
IF known_blockers is non-empty:
    FOR EACH blocker WHERE resolution is null:
        # PRIMARY: Did unblocking goal complete?
        IF blocker.unblocking_goal completed: resolve

        # Pre-probe retrieval (G5 / R7): load prior probe-attempt RB before
        # firing the canonical companion script. Without this, repeated
        # blocker re-probes use the same synthetic shape session after session
        # and miss the canonical-probe lesson encoded in rb-246 / guard-147.
        # Per .claude/rules/retrieve-before-deciding.md decision point 4
        # ("re-probing a blocker") and .claude/rules/probe-with-canonical-code-path.md.
        Bash: retrieve.sh --category "blocker probe {blocker.component} canonical companion script" --depth shallow
        From the returned JSON:
          - guardrails[] mentioning canonical-probe, companion-script, synthetic-probe
          - reasoning_bank[] entries describing prior probes of {blocker.component}
            or its sibling components (same skill family)
        Surface to the probe step below:
          - The exact companion_script name(s) the canonical probe should call
          - Failure modes of synthetic probes for this component (rb-246, rb-225)
          - Any prior probe-attempt RB that already established the component
            is fail-open / no-probe (skip the probe, go straight to resolution)
        Fail-open: if retrieve.sh errors, log and proceed to the probe.

        # SECONDARY: Probe infrastructure — but no_probe means "unknown", not "broken"
        Bash: result=$(bash core/scripts/infra-health.sh check {component})
        IF status == "ok": resolve
        ELIF status == "provisionable": attempt provisioning
        ELIF status == "no_probe":
            # No probe exists — can't verify either way.
            # After 3 sessions, clear the blocker and let goals fail-fast if still broken.
            # Re-encountering the failure will re-create the blocker with fresh evidence.
            IF blocker.detected_session + 3 <= current_session:
                resolve with reason "no_probe: cleared after 3-session expiry (fail-open)"
                Log: "BLOCKER EXPIRED (no_probe): {blocker.blocker_id or blocker.id} — letting goals attempt"
        ELSE: log probe failed

    # Phase 0.5b.0.5: Capability Recheck Sweep (see core/scripts/blocker-recheck.sh)
    # For aged blockers routed to [user] or [agent, user], re-run the capability
    # gate against the original failure_reason. If the gate now matches an
    # agent-provisionable capability that was overlooked at creation time,
    # auto-clear the blocker and write an Investigate goal so the retrieval
    # lapse gets learned from instead of buried.
    #
    # Runs BEFORE Phase 0.5b.1 so the user is not notified about a blocker
    # that is actually agent-fixable right now. Dry-run by default — pass
    # --apply to actually clear. Recommended cadence: every aspiration-loop
    # iteration, max-age-hours = config.proactive_escalation.blocker_age_hours.
    # NO known_blockers PRECONDITION (g-115-4328): run this call unconditionally. The
    # script enumerates both blocker stores itself (the per-agent `known_blockers` WM slot
    # AND the durable `blocker_ref` on goal records) and is cheap + safe when both are
    # empty. Meter tier `medium` still gates it under pressure.
    # Rationale (WHY gating on known_blockers made the sweep unreachable): core/config/rationale/aspirations-precheck-phase-notes.md § 0.5b.0.5 no precondition
    Bash: bash core/scripts/blocker-recheck.sh \
            --max-age-hours {config.proactive_escalation.blocker_age_hours} \
            --apply
    # The script's JSON output includes `cleared` count and
    # `investigate_goals_created`. If cleared > 0, those blockers are
    # already resolved in working memory and their unblocking goals are
    # pending; skip to next iteration. Goal-sourced entries are REPORT-ONLY —
    # they are counted and surfaced but never auto-cleared (guard-1978: this
    # sweep decides on a keyword match with no probe behind it, and clearing
    # one would mutate a GOAL, usually another agent's).

    # Phase 0.5b.1: Proactive escalation for aged blockers
    IF config.proactive_escalation.blocker_age_hours:
        Bash: wm-read.sh proactive_escalation_log --json
        FOR EACH blocker WHERE resolution is null:
            # LEGACY-SHAPE TOLERANCE (g-115-3348). The documented schema
            # (handoff-working-memory.md) names these `blocker_id` and
            # `detected_at`, and both writers now emit them. But blockers
            # created BEFORE that fix are live in working memory carrying
            # create-blocker.py's `id`/`created_at` instead. Normalize ONCE
            # here so every read below keys on one name -- previously
            # blocker.detected_at was absent for those, so age_hours was
            # undefined and this entire escalation could never fire, while
            # blocker.blocker_id was None so the cooldown lookup could never
            # match the real id string /notify-user Step 3 writes.
            # Do NOT "fix" this by flipping the reads to id/created_at:
            # infra-health.py streak blockers correctly use blocker_id and
            # would break. Bounded migration shim -- removable once fleet
            # blockers have cycled.
            bid      = blocker.blocker_id or blocker.id
            detected = blocker.detected_at or blocker.created_at
            age_hours = hours_since(detected)
            IF age_hours >= config.proactive_escalation.blocker_age_hours:
                # Re-send cooldown uses re_escalation_hours (default 24), NOT blocker_age_hours
                # (first-fire age only). Before g-115-2400 blocker_age_hours served both roles,
                # so the protocol letter demanded a repeat email every 2h (effective 1h with the
                # meta override) for a standing human-gated blocker — a cadence no session obeyed,
                # producing the silent-skip-judgment pattern instead. Coverage entries appended by
                # /notify-user Step 3 (any outbound notification naming the blocker_id, e.g. a
                # completion-report digest) count as escalations here — newest sent_at wins.
                last_escalation = newest entry in proactive_escalation_log where blocker_id == bid
                IF last_escalation is null OR hours_since(last_escalation.sent_at) >= config.proactive_escalation.re_escalation_hours:
                    Notify the user:
                        category: blocker
                        subject: "Blocker persisting {age_hours:.0f}h: {blocker.reason}"
                        message: |
                            Blocker {bid} has been active for {age_hours:.0f} hours.
                            Type: {blocker.type}
                            Affected goals: {blocker.affected_goals}
                            Unblocking goal: {blocker.unblocking_goal}

                            The one thing that would unblock this:
                            {action_description_based_on_blocker_type}
                    echo '{"blocker_id":"{bid}","sent_at":"{now}"}' | Bash: wm-append.sh proactive_escalation_log

    echo '<updated_blockers_json>' | Bash: wm-set.sh known_blockers
Bash: bash core/scripts/execution-diary.sh phase-end phase-0.5b-blockers
```

## Phase 0.5b.1b: Inbox-Alert Age Escalation (g-115-848 — closes g-115-822 finding 2)

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5b.1b) — `bash core/scripts/load-precheck-digest.sh`. `iteration-open.sh` ran this lane: read the body when it printed a finding here or read BLIND.

## Phase 0.5b.1c: User-Blocker Digest Escalation (g-115-3926)

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5b.1c) — `bash core/scripts/load-precheck-digest.sh`. `iteration-open.sh` ran this lane: read the body when it printed a finding here or read BLIND.

## Phase 0.5b.2: Dependency Timeout Escalation

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5b.2) — `bash core/scripts/load-precheck-digest.sh`. `iteration-open.sh` ran this lane: read the body when it printed a finding here or read BLIND.

## Phase 0.5b.2b: Handoff Aging Escalation (Item 3; bash-enforced g-115-1524)

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5b.2b) — `bash core/scripts/load-precheck-digest.sh`. `iteration-open.sh` ran this lane: read the body when it printed a finding here or read BLIND.

## Phase 0.5b.3: Structured Precondition Auto-Clear Sweep

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5b.3) — `bash core/scripts/load-precheck-digest.sh`. `iteration-open.sh` ran this lane: read the body when it printed a finding here or read BLIND.

## Phase 0.5b.4: Stale-Defer Dependency Sweep (g-115-154)

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5b.4) — `bash core/scripts/load-precheck-digest.sh`. `iteration-open.sh` ran this lane: read the body when it printed a finding here or read BLIND.

## Phase 0.5b.6: Parent-Goal Supersession Sweep (g-248-85)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.7

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5b.6) — `bash core/scripts/load-precheck-digest.sh`. g-115-6583.

## Phase 0.5b.7: Unblock-Parent-Status Sweep (g-250-76, rb-908)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.8

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5b.7) — `bash core/scripts/load-precheck-digest.sh`. g-115-6583.

## Phase 0.5b.8: Routing-Audit Target-Status Sweep (g-115-1353, rb-1478)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.8.5

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5b.8) — `bash core/scripts/load-precheck-digest.sh`. g-115-6583.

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

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5b.9) — `bash core/scripts/load-precheck-digest.sh`. g-115-6583.

## Phase 0.5b.10: Defer-Drift Detective Check (g-115-1406, rb defer-drift)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.11

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5b.10) — `bash core/scripts/load-precheck-digest.sh`. g-115-6583.

## Phase 0.5b.11: Reason-Less-Blocked Sweep (g-115-2595, g-115-2591 lineage)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.12

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5b.11) — `bash core/scripts/load-precheck-digest.sh`. g-115-6583.

## Phase 0.5b.12: Blocked-Signal Resolution Sweep (g-115-3241)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.13

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5b.12) — `bash core/scripts/load-precheck-digest.sh`. g-115-6583.

## Phase 0.5b.13: Reclaim — Stale-Defer Audit (lane B)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.14

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5b.13) — `bash core/scripts/load-precheck-digest.sh`. g-115-6583.

## Phase 0.5b.14: Reclaim — User-Participant Audit (lane P)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.15

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5b.14) — `bash core/scripts/load-precheck-digest.sh`. g-115-6583.

## Phase 0.5b.15: Human-Blocked Defer Join (lane H) — g-115-3156
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.16

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5b.15) — `bash core/scripts/load-precheck-digest.sh`. g-115-6583.

## Phase 0.5b.16: Dependency-Cycle Sweep (g-115-3875)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.17

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5b.16) — `bash core/scripts/load-precheck-digest.sh`. g-115-6583.

## Phase 0.5b.17: Hypothesis-Terminal Goal Sweep (g-115-3355)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.18

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5b.17) — `bash core/scripts/load-precheck-digest.sh`. g-115-6583.

## Phase 0.5b.18: Locus Sweep (g-115-6684)
IF decision == "drop": SKIP this phase; continue to Phase 0.5b.19

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5b.18) — `bash core/scripts/load-precheck-digest.sh`. g-115-6583.

## Phase 0.5b.19: Self-Blocked Defer Sweep (g-115-7871)
IF decision == "drop": SKIP; continue to Phase 0.5b.20

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phases 0.5b.19-0.5b.21) — `bash core/scripts/load-precheck-digest.sh`. g-115-6583.

## Phase 0.5b.20: Phantom-Goal Audit (g-115-7871)
IF decision == "drop": SKIP; continue to Phase 0.5b.21

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phases 0.5b.19-0.5b.21) — `bash core/scripts/load-precheck-digest.sh`. g-115-6583.

## Phase 0.5b.21: Hardcoded-Scope Audit (g-115-7871)
IF decision == "drop": SKIP; continue to Phase 0.5b.23

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phases 0.5b.19-0.5b.21) — `bash core/scripts/load-precheck-digest.sh`. g-115-6583.

## Phase 0.5b.23: Abandoned-Claim Detector (g-306-445)
IF decision == "drop": SKIP; continue to Phase 0.5c

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5b.23) — `bash core/scripts/load-precheck-digest.sh`. g-306-445.

## Phase 0.5c: Recurring-Goal Precondition-Filter lastAchievedAt Sweep
IF decision == "drop": SKIP this phase; continue to Phase 0.5c.1

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5c) — `bash core/scripts/load-precheck-digest.sh`. g-115-6583.

## Phase 0.5c.1: Recurring-Goal Starvation Detector (g-115-3921)
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check recurring-starvation-check)
IF decision == "drop": SKIP this phase; continue to Phase 0.5e

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5c.1) — `bash core/scripts/load-precheck-digest.sh`. `iteration-open.sh` ran this lane: read the body when it printed a finding here or read BLIND.

## Phase 0.5e: Skill-Invocation Cadence Battery (g-115-2984, fix for g-115-2982)

ONE call runs the cadence gate checks for the SIX skill-invocation cadences —
fresh-eyes-review (0.5e, 25 goals), fresh-eyes-program (0.5e.5, 100),
fresh-eyes-tree (0.5e.7, 200), felt-sense (0.5f, 75), curriculum (0.5i, 24h),
evolution (0.5j) — and reports which FIRE. This REPLACES the six separate
per-phase `<cadence>-cadence-check.sh` gate calls (the old Phases
0.5e/0.5e.5/0.5e.7/0.5f/0.5i/0.5j, now collapsed here). The battery's output
re-derives the full cadence set from `core/scripts/_cadence_registry.py` (SSOT)
so a cadence can never silently fall out of the protocol; post-autocompact,
"run the cadence battery" is the ONE line that must survive summarization.
Rationale (WHY felt-sense starved 581 goals when its phase was abbreviated): core/config/rationale/aspirations-precheck-phase-notes.md § 0.5e cadence battery

Scope: l1-skew (Phase 0.5g) and health-regression (Phase 0.5h) are NOT in the
battery — they keep their own phases below. l1-skew self-acts (posts findings to
the board inside its own script, so it cannot starve via the skill-skip mode);
health-regression has a multi-step verify/verdict/revert flow that does not fit
the uniform "gate → exit 0 → invoke one skill" shape. Both sit outside the
skill-invocation-skip starvation class this fix targets.

**Do NOT re-derive health-regression's exclusion from its mode.** This paragraph
read "health-regression is DORMANT (collect-only)" until 2026-07-30; that premise
expired on 2026-07-14 when `health_regression.mode` advanced to `full` under
explicit user authorization (verified: `health-regression-check.sh --json` returns
`"mode": "full", "calibrated": true`). The exclusion never rested on dormancy —
it rests on the multi-step SHAPE above, which is unchanged and still true. The
trap is that a reader who notices the subsystem is live may read the stale reason
as lapsed and add it to the battery, where its three-call flow does not fit.

The battery is READ-ONLY (the cadence checks only read goal-count vs last-fire)
and does NOT read the budget meter — the checks are cheap, so the meter's
tight-zone `deferrable` drop is applied at DISPATCH time here (gating the
EXPENSIVE skill invocation, not the cheap check).

```
Bash: bash core/scripts/precheck-cadence-battery.sh
IF output matches "[cadence-battery] all <N> cadence gates noop — nothing to fire":
    # <N> is the REGISTERED count printed by the battery, not a literal. It read
    # "all 6" here until 2026-08-02 (g-115-4691 added a 7th) — a hardcoded count
    # in the SKIP condition silently stops matching the moment the registry
    # grows, which is guard-1715 (an enumerator's all-clear is bounded by the
    # population IT declares, not the one the reader remembers). Read the count
    # the battery prints; do not carry one.
    SKIP all cadence dispatch — continue to Phase 0.5g.
IF output reports wrapper_failed OR carries an error= line:
    Fall back to running each cadence check individually (the six
    `*-cadence-check.sh` gates in _cadence_registry). The battery never blocks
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
                         # last_strategic_scan stamp: whichever fires first
                         # stamps it (Phase S5, the single writer per guard-155)
                         # and the other sees a fresh stamp and no-ops. Same
                         # pairing evolution uses with Phase 8.8.
                         # This gate covers the TIME trigger only. Phase 1.5
                         # keeps goal_cadence + recurring_settling, which can
                         # only fire SOONER — so the 4h bound enforced here is
                         # what makes starvation structurally impossible.
    felt-sense         → Invoke /felt-sense-checkin --cadence
    evolution          → Invoke /aspirations-evolve
                         # its MANDATORY final write stamps last_evolution_at_time +
                         # bumps evolutions_this_session (loop-state-bump-counters
                         # --evolution-fired), keeping it idempotent with Phase 8.8
                         # and respecting global.max_evolutions_per_session
    curriculum         → # guard-33 invariant: NEVER call curriculum-promote.sh directly;
                         # promotion routes ONLY through /curriculum-gates.
                         Bash: eval_json=$(bash core/scripts/curriculum-evaluate.sh)
                         # FOUR response shapes, not one (g-115-3607). Only `gates` is
                         # present in every non-error shape; the scalars are branch-local:
                         #   unconfigured  -> configured:false, all_passed, gates
                         #   stage-missing -> error (NO configured key at all)
                         #   TERMINAL      -> configured, current_stage, all_passed:true,
                         #                    terminal_stage:true, gates:[]   <- early
                         #                    return at curriculum.py:392, omits the four
                         #                    scalars below
                         #   full          -> + stage_name, gates_total,
                         #                    gates_passed_count, next_stage
                         # So branch on SHAPE before reading any shape-local field.
                         Parse eval_json: configured, error, all_passed, gates,
                                          current_stage, terminal_stage, stage_name, next_stage
                         # Stamp the cadence slot AFTER evaluate (bare quoted-ISO; stamping
                         # after means a skipped/failed eval re-fires next iteration).
                         Bash: printf '"%s"' "$(date +%Y-%m-%dT%H:%M:%S)" | bash core/scripts/wm-set.sh last_curriculum_eval
                         IF eval_json.error is non-null:
                             Output: "▸ CURRICULUM: evaluate returned an error ({error}) — snapshot NOT refreshed"
                             continue
                         IF eval_json.configured == false: continue  # no curriculum for this agent
                         IF eval_json.terminal_stage == true:
                             # all_passed:true with zero gates is the CORRECT steady state
                             # at the end of the curriculum, NOT a pending promotion. Without
                             # this branch the ELSE below fired and rendered
                             # "re-evaluated None — None/None gates pass (not yet promotable)",
                             # asserting the opposite of the truth and sending a reader
                             # chasing a phantom gate failure.
                             Output: "▸ CURRICULUM: {current_stage} is the TERMINAL stage (no graduation gates) — all_passed=true is the correct end state, nothing to promote; snapshot refreshed"
                             continue
                         # Derive the counts from `gates` rather than the gates_total /
                         # gates_passed_count scalars: `gates` is the one field every shape
                         # carries, so the render cannot go None/None if a new shape appears.
                         gates_total        = len(eval_json.gates)
                         gates_passed_count = count of eval_json.gates where passed == true
                         IF eval_json.all_passed == true AND eval_json.next_stage is non-null:
                             Output: "▸ CURRICULUM: all gates pass at {stage_name} — routing to /curriculum-gates for promotion to {next_stage} (guard-33, register+defer)"
                             invoke /curriculum-gates   # non-blocking, deduped
                         ELSE:
                             Output: "▸ CURRICULUM: re-evaluated {stage_name} — {gates_passed_count}/{gates_total} gates pass (not yet promotable); snapshot refreshed"
```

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

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5g) — `bash core/scripts/load-precheck-digest.sh`. g-115-6583.

## Phase 0.5g.5: Scar-Tissue Check (subtractive gradient — complexity budget)
IF decision == "drop": SKIP this phase; continue to Phase 0.5g.6

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5g.5) — `bash core/scripts/load-precheck-digest.sh`. g-115-6583.

## Phase 0.5g.6: Completed-Not-Closed Triage (unbanked finished work)
IF decision == "drop": SKIP this phase; continue to Phase 0.5g.7

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5g.6) — `bash core/scripts/load-precheck-digest.sh`. g-115-6583.

## Phase 0.5g.7: Completed-Not-Closed DRAIN (bounded per-iteration obligation)

Phase 0.5g.6 REPORTS the backlog on a cadence; this phase CONSUMES it, a few
goals per iteration, as an obligation the reducer discharges before selecting new
work. Worker-loop Phase 4a now closes each unit at end of unit (so steady-state
inflow is ~0), and THIS phase drains what still lands here (crashed Bodies,
pre-fix backlog, Phase 3.7 STRANDED holds).
Rationale (WHY 360 of 361 open claims were finished work nobody closed): core/config/rationale/aspirations-precheck-phase-notes.md § 0.5g.7 drain phase

Tier is **always-run**: it is bounded (default 3 rows, `completed_not_closed_drain
.per_iteration` in `core/config/aspirations.yaml`), costs one ~1s daemon read,
and it is an obligation, not a sweep — the tight zone is exactly when a backlog
would otherwise be deferred forever.

```
Bash: bash core/scripts/completed-not-closed-slate.sh
# Report-only (no --apply exists, and none must be added — see the 0.5g.6 note
# above for the two measured-rejected remedies). Prints the FULL population beside
# the bounded slate (guard-3830: a batch bound is never a scan result), the OLDEST
# eligible rows first, each with the note's OWN first line and any other goal
# ids the note names. Rows younger than `min_claim_age_hours` are held back
# (a live Body closes its own unit at Phase 4a; a fresh open+noted row is a Body
# mid-close, not backlog) and the reducer's own SID is excluded.
#
# POPULATION (widened 2026-08-16, zeta msg-20260816-195023-zeta-5111): OPEN
# (in-progress OR pending), non-recurring, `outcome_note` set, NO `defer_reason`.
# "Yours" = claimed_by you, OR unclaimed with `executed_by` you (a released
# claim keeps the note and the executor stamp, loses the holder). The first cut
# read only in-progress+claimed and reported ~clean while 220 pending goals
# carried a note (guard-1802: predicate narrower than the creating path).
# Each slate row prints `<status>/via-<claim|executed_by>`: a `pending/via-
# executed_by` row is one you executed and released — dispose it the same way;
# the close needs no live claim. Deferred rows are deliberately absent: the
# defer/precondition lanes own and re-probe them.

IF slate is EMPTY: continue to Phase 0.5h. (An empty slate with a non-zero
    population is the age gate holding fresh rows back — say so; it is not a
    drained backlog.)

FOR EACH slate row — DISPOSE IT. This is LLM judgment per goal, never a
predicate (guard-2852c: LENGTH IS NOT VERDICT; the note head is necessary,
not sufficient):
    1. READ THE RECORD, authoritatively — not the slate line — through the
       slate's COMPACT reader, never the raw record:
       Bash: bash core/scripts/completed-not-closed-slate.sh --show <goal-id>
       It prints status/holder/verification/description-head + `outcome_note`,
       which `--note-from` pages. It CANNOT page `progress_note` (re-reads
       its head, guard-6952); use goal-note-tail.sh. Do NOT use
       `aspirations-query.sh --goal-field id … --full` here: that is 10k+ chars
       per goal, three per iteration, twice each, and a triage agent following
       exactly that instruction died of autocompact thrash on 2026-08-16.
       Re-check `status`/`claimed_by` on the first line of that read — another
       agent (or the recurring drain goal) may have disposed it since the slate
       printed. If it is no longer OPEN (in-progress/pending), now carries a
       `defer_reason`, or is now claimed by someone else, SKIP it and count it
       as `skipped-moved`.
    2. CROSS-RECORD CLAIMS (guard-3824 / guard-3880 — a note head structurally
       cannot settle a claim about a DIFFERENT record). If the note says a
       residue was "filed as / folded into / routed to / relayed to" something:
       open the named record and confirm the token it says was written is there
       (`completed-not-closed-slate.sh --show <other-id> --note-chars 600`, or
       the board / tree node). If the claim names NO id, that is the tell — a real filing has
       an id: FILE the residue yourself before closing (guard-3880: the reducer
       close is the LAST moment a relayed finding can acquire an owner). If the
       named record lacks the promised content, either write it now (cheap) or
       HOLD.
    3. DISPOSITION — exactly one of:
       CLOSE   — the note states completion AND the verification outcomes are
                 met on the evidence it cites (and step 2 passed). Close through
                 verify, so every close gate sees a drained close (g-375-146):
                 Bash: bash core/scripts/iteration-close.sh --phase verify --drain --goal <goal-id> \
                         --status completed --source <world|agent> --outcome <deep|routine> \
                         --key-finding "<one line, <=200 chars, from the note's own head>" \
                         [--outcome-note-file <copy of the note + your OUTCOME rows>]
                 # Your judgment is per outcome, so write it: a note without one
                 # "OUTCOME <n>: MET — <value>. Source: ..." row per outcome is
                 # refused by the closure-evidence gate. Append the rows to a copy
                 # of the note; an outcome you cannot source from here is a HOLD.
                 # rc 1 = REFUSED: the row stays open. Name the gate in the
                 # conservation line and --hold it, except a CLOSE REVIEW refusal,
                 # which the slate already holds until a verdict answers. rc 2 is
                 # a malformed call: fix it per its usage line and retry.
                 # Rationale (WHY the drain closes through verify): core/config/rationale/completed-not-closed-drain.md
       RELEASE — the note says work REMAINS against a future gate (elapsed
                 time, a deploy, a partner's leg) — release the claim AND write
                 the structured defer in the SAME step, never a bare release
                 (g-115-5177: a bare release re-arms re-execution of finished
                 work at rank 1 on fresh metadata):
                 Bash: bash core/scripts/aspirations-release.sh <goal-id> --source <world|agent>
                 Bash: bash core/scripts/aspirations-update-goal.sh --source <world|agent> <goal-id> defer_reason "precondition_unmet: <the gate, verbatim from the note>"
                 (on a `via-executed_by` row there is no claim: release is an
                 idempotent no-op that reports had_claim=false — not an error;
                 the defer write is the operative step)
                 (or `blocked` + blocker_ref if the note names an unfixable
                 blocker; `human_blocked:` only for a genuinely human gate)
       HOLD    — the evidence is genuinely ambiguous (note head is a title
                 echo, no verdict; a stated Phase 3.7 STRANDED hold; a claim
                 you cannot check now). RECORD it — a HOLD that writes nothing
                 is re-served next iteration, and because the slate is
                 oldest-first and bounded, three permanent holds starve every
                 row behind them forever (found by the 2026-08-16 review):
                 Bash: bash core/scripts/completed-not-closed-slate.sh --hold <goal-id> --reason "<one line>"
                 The row is held back for `hold_ttl_hours` (24h) and then
                 RESURFACES carrying its hold_count and last reason (a lease with
                 a release path, guard-3419 — never a permanent exclusion). On
                 the THIRD hold of one goal, file an Investigate rather than
                 hold again; the ledger touches no goal record.
    4. Re-read the record after the write (`--show <goal-id> --note-chars 0`)
       and confirm the status you intended landed on its first line (the echo
       is not proof; own-cloud writes can be lost silently).

PEER LEG — "completions across agents" (2026-08-16). The slate is
holder-scoped by design (the HOLDER's reducer judges its own units), which
leaves one population with no drainer at all: a DORMANT or RETIRED holder's
finished work. stranded-claim-sweep KEEPs noted claims (never a close),
SKIP_STATUSES hides them from every selector, and no peer's slate enumerates
them — so they sit at in-progress until the holder returns, which for a
retired agent is never. The slate prints "other holders' noted-open goals:
<peer>:<n>[<u> unclaimed](oldest <h>h)" whenever any exists — an UNCLAIMED
row is keyed by its `executed_by`, so a dormant executor's released units are
counted under that peer too. FOR EACH such peer whose oldest row is older
than 48h:
    Bash: bash core/scripts/liveness-check.sh --agent <peer> --json
    IF verdict is `dormant` OR `retired` (NEVER on `alive` or `unknown` —
       check-team-state-before-silent.md rule 6; an alive peer drains its own,
       and `unknown` means the signal disagreed, not that the peer is gone):
        Bash: bash core/scripts/completed-not-closed-slate.sh --agent <peer> --min-age-hours 48
        Dispose its rows by the SAME per-row protocol above (--show, cross-record
        check, CLOSE / RELEASE / HOLD), within the SAME per-iteration bound —
        the peer rows share the `per_iteration` budget with your own; never
        exceed it. Say "cross-agent drain of dormant <peer>" in each
        key_finding / defer_reason so the record shows who closed it and why
        it was not the holder. `--hold` writes to YOUR OWN ledger
        (`agents/<you>/session/cnc-drain-holds.jsonl`) on EVERY lane including
        this one, and the slate reads the file it wrote (g-115-6494). A hold is
        a decision YOU made about a row, not a property of the row's holder.
        Do NOT pass `--agent` to `--hold` to "match" the read (history:
        core/config/rationale/completed-not-closed-drain.md). Consequence to
        expect: a hold you take on a peer lane suppresses that row for YOU only;
        another agent draining the same lane holds it independently.
    ELSE: leave them; state the verdict in the conservation line.
    `(unattributed)` rows (no claim AND no `executed_by` — pre-E1 records, or
    a note written outside a claim) have no holder to be dormant: whoever's
    iteration this is drains them, oldest first, within the same bound —
    `completed-not-closed-slate.sh --agent "(unattributed)" --min-age-hours 48`
    (the literal holder key the slate uses; nothing else matches it).

CONSERVATION LINE (guard-990) — one line in the turn, always:
    "▸ cnc-drain: population=<mine_noted> slate=<n> consumed=<n> = closed <a> +
     released <b> + held <c> + refused <e> [<goal>:<gate> …] + skipped-moved <d>;
     dropped=<dropped> recent_hold=<mine_held_back_recent_hold>; peers=<peer:verdict:consumed …>"
    consumed MUST equal closed + released + held + refused + skipped-moved (a
    refused row counts once, as refused, even when you --hold it). A run whose
    numbers do not add up has dropped an item; find it before continuing.

Then continue to Phase 0.5h.
```

**Relationship to the recurring drain goal g-115-6337.** That goal is the DEEP
pass (batch 10, full population census + trend, findings post) on a 12h cadence
and stays. This phase is the trickle that runs whether or not the selector ever
picks that goal, so a backlog can no longer accumulate merely because fresher
work outranked it. Both use the same canonical writers, so there is nothing to
reconcile between them; the only shared rule is: never bulk, always by evidence.

## Phase 0.5h: Health-Regression Detection + Revert Sweep (health-ledger subsystem)
IF decision == "drop": SKIP this phase; continue to Phase 1

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Phase 0.5h) — `bash core/scripts/load-precheck-digest.sh`. g-115-6583.

## Folded 0.5i + 0.5j: Curriculum and Evolution cadences, now in the Phase 0.5e Cadence Battery (g-115-2984)
Not chain phases — they carry no drop-branch; both CHECKS run inside Phase 0.5e.

▸ Body in `core/config/aspirations-precheck-digest.md` (§ Folded 0.5i + 0.5j) — `bash core/scripts/load-precheck-digest.sh`. g-115-6583.

## Phase 1: Recurring Goal Check

```
check_recurring_goals()
# Ensures recurring goals are properly tracked and due goals are flagged
```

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
