---
name: aspirations-strategic-scan
description: "Performs a strategic environmental scan: reads world signals, recurring-goal outputs (infra health, email, audit trails), knowledge-tree frontier, portfolio health, and intrinsic motivation — then generates new aspirations from external observation rather than introspection. Use whenever the aspirations loop hits the strategic-scan cadence (every N iterations), the goal pipeline looks thin, or the orchestrator needs fresh work driven by real-world signal instead of self-generated ideas."
user-invocable: false
parent-skill: aspirations
conventions: [aspirations, goal-schemas, tree-retrieval, infrastructure]
minimum_mode: autonomous
execution_history:
  total_invocations: 0
  outcome_tracking:
    successful: 0
    unsuccessful: 0
    success_rate: 0.0
  last_invocation: null
revision_id: "skill-bootstrap-aspirations-strategic-scan-f6bdae"
previous_revision_id: null
---

# /aspirations-strategic-scan -- Strategic Environmental Scan

Periodically "step back and look at the world." Unlike sparks (reactive to one goal)
or evolution (watching agent learning curves), this skill reads the ENVIRONMENT --
recurring goal outputs, knowledge freshness, portfolio balance, and unexplored territory
-- and generates work from what it observes.

**Design principle**: Sparks ask "what did I just learn?" Evolution asks "how am I growing?"
Strategic scan asks "what does the world need?" This is the intrinsic motivation engine.

## Inputs

- `scan_trigger`: Why the scan was triggered ("goal_cadence", "recurring_settling", "time_cadence")
- `source`: Source identifier for goal/aspiration creation

## Step 0: Load Conventions

`Bash: load-conventions.sh` with each name from the `conventions:` front matter.
Read only the paths returned (files not yet in context). If output is empty, proceed.

## Step 0.5: World-Scoped Phases Come From The Fleet Snapshot (g-115-10714)

S2a, S2b, S3 (axes 1/1b/2, S3c), S4a and S4b read WORLD stores; every agent's pass reproduced one
answer (16 ledger rows on 2026-10-25, 14 on 10-26). ONE call replaces those analyzers:

```
Bash: bash core/scripts/strategic-scan-world.sh ensure --record     # do not pipe it
IF rc == 0 or 4:   # REUSED or COMPUTED; controls ran; it recorded the ledger entry (and S3c slot on WRITE)
    S2a, S2b, S3, S4a, S4b are DONE: do NOT re-run their bodies. Add its `signals`. COMPUTED
    ("LEDGER OWNER: yes") runs the S2a attach/stop-condition (Phase S2; strategic-scan-owned-signals.md).
    rc 4: do by hand what stderr names.
ELSE:         # rc 2 = a control failed or an input was unreadable (nothing published); rc 3 = setup
    Read core/config/strategic-scan-world-fallback.md and run those phase bodies by hand; say in
    the ledger row that the snapshot was unavailable. rc 0 or 4 never reads it.
```

Append by hand as printed, under its dated heading: a block opened any other way, such as a bare `- `
bullet, is refused by the readings-ledger merge handler when a peer appends concurrently (guard-7877).

STILL PER-AGENT every scan: S1, S3b, S4.5, S4.6, S5 including the `last_strategic_scan` stamp. The
snapshot never gates the stamp (guard-2585) and expires with `strategic_scan.hours_cadence`. Why:
`core/config/rationale/strategic-scan-world-snapshot.md`.

## Phase S1: Recurring Goal Output Review

Read recent execution history for each recurring goal. Recurring goals are the agent's
"sensors" -- they periodically observe the world and produce data. This phase reads
that data and looks for signals that demand new work.

```
# ⛔ S1's sensor-gate finding is ALREADY OWNED (open owner g-115-3215; re-verify before
# acting): file nothing about the gate or the selection, and re-measure rather than inherit
# its numbers. History and the release: core/config/strategic-scan-owned-signals.md § S1.
#
# ⚠ S1 IS A FLEET READ (g-115-3215): world sensors are run by whichever agent picks them up,
# and one agent's store read 7 of 30 records, 14 days behind the fleet. --fleet runs
# `experience-read.sh --goal` per agent store and does the census: report each row's mine/fleet,
# newest_local/newest_fleet/lag_days, and name result.mine_lt_2 and result.dropped (fleet < 2,
# too few for a trend). result.degraded: name the result.read_errors stores beside any trend;
# their counts are missing, not zero. Evidence: the script's docstring. File nothing.
# Selection is a script (strategic-scan-sensors.py): it refreshes and reads the FULL compact,
# keeps recurring goals with achievedCount >= 2, ranks them by lastAchievedAt with a SHELVE
# stamp (lastAchievedAt == last_shelved_at, g-115-7126) ranked last, and caps at 10. When it
# keeps none it prints the zero-guard WARN (g-115-3246: the fleet HAS recurring sensors, so 0
# means the file read lacks `achievedCount`, not that the fleet is quiet) -- copy that line.
# rc 2 = no compact, or no experience store, could be read: say so, do not report "no
# recurring-sensor signals".
Bash: bash core/scripts/strategic-scan-sensors.sh --json --fleet --entries 3
recurring_goals = [rg in result.selected where rg.dropped is null]
IF result.warn: Output: result.warn

signals = []
FOR EACH rg in recurring_goals:
    entries = rg.entries   # 3 newest fleet-wide: id, agent, created, summary, content_path

    # S1a: Regression detection
    # Are metrics, health indicators, or quality measures getting WORSE
    # across recent entries? The LLM interprets the experience text --
    # this is domain-agnostic because any recurring goal's output works.
    # Look for: error counts increasing, success rates decreasing,
    # response times increasing, data quality declining, scores dropping.
    IF entries show worsening trend across 2+ consecutive executions:
        signals.append({
            type: "regression",
            source_goal: rg.id,
            aspiration: rg.aspiration,
            description: "Recurring goal '{rg.title}' shows worsening trend: {what_is_declining}",
            severity: "HIGH",
            evidence: [concise entry summaries]
        })

    # S1b: Anomaly detection
    # Did the most recent execution produce results significantly
    # different from the prior pattern? Not necessarily worse -- just different.
    # Anomalies are worth investigating because they signal change.
    IF latest entry is significantly different from prior entries:
        signals.append({
            type: "anomaly",
            source_goal: rg.id,
            aspiration: rg.aspiration,
            description: "Anomaly in '{rg.title}': {what_changed}",
            severity: "MEDIUM",
            evidence: [concise entry summaries]
        })

    # S1c: Stagnation detection
    # Has this recurring goal produced identical/near-identical results
    # for 3+ consecutive executions? If so, the monitoring may need to
    # look at something different, or the thing being monitored is stuck.
    IF all entries are semantically identical for 3+ executions:
        signals.append({
            type: "stagnation",
            source_goal: rg.id,
            aspiration: rg.aspiration,
            description: "Recurring goal '{rg.title}' producing identical results for {N} executions -- monitoring may need to evolve or the subject is stuck",
            severity: "LOW",
            evidence: [latest entry summary]
        })
```

## Phase S2: Knowledge Frontier Scan

> S2a and S2b come from Step 0.5. Their by-hand bodies are in
> `core/config/strategic-scan-world-fallback.md`, read only on its rc 2 or 3. The attach
> step below is not in the snapshot.

```
# ⛔ Already owned (newest pending owner g-115-5198): file no goal; report the raw /
# re-verify / suspect split as an observation and route nothing to S5.
# COMPUTED pass (Step 0.5 "LEDGER OWNER: yes") or after a by-hand S2a: Read
# core/config/strategic-scan-owned-signals.md § S2a and follow its attach and stop condition
# (attach to g-115-5198 only via goal-field-append.sh --skip-if-present: token presence, not
# judgment; `reason: reproduction` routes one readings row instead). A failed Read: say so, attach nothing.
```

## Phase S3: Aspiration Portfolio Health

> Axes 1/1b/2 and S3c's figures come from Step 0.5. Their by-hand bodies are in
> `core/config/strategic-scan-world-fallback.md`, read only on its rc 2 or 3. S3b stays
> yours every scan; Step 0.5's `--record` does the S3c write.

```
# S3b: Self priority coverage
Bash: work-alignment.sh coverage   # rc 2: read self.md, match by hand
# self_priorities: self.md's numbered bold items and ## headers. covered_by, a word
# match in ONE text, is a hint, not a verdict.
uncovered = [p for p in self_priorities if you judge no active_titles entry serves it]

IF uncovered:
    signals.append({
        type: "uncovered_priorities",
        description: "{len(uncovered)} Self priorities without active work: {uncovered[:3]}",
        severity: "MEDIUM",
        priorities: uncovered[:5]
    })
```

## Phase S4: Curiosity and Novelty Seeking (Intrinsic Motivation)

> S4a and S4b come from Step 0.5. Their by-hand bodies are in
> `core/config/strategic-scan-world-fallback.md`, read only on its rc 2 or 3.

## Phase S4.5: Silent-Gap / Orphaned-Asset Audit (g-318-11)

Four detectors behind the rb-245 zero-count gate and open-goal dedup; why: the script's
docstring. The audit self-files via `--apply` (its own dedup + rb-245 are the gate
spurious/duplicate finds never pass), so its gaps do NOT also feed the S5 `signals`
list -- that would double-file.

One call runs the S4.5 audit and then the S4.6 cadence, each with its own command
(both `--apply`) and timeout; the script's docstring names them.

```
# Direct py -3 (NOT a bash wrapper) per rb-225/rb-247 (Windows bash-subprocess hang).
Bash: py -3 core/scripts/strategic-scan-audits.py   # timeout 600000
Output each section as printed. S4.5's: the counts, up to five NEW rows, one row per filing.
A section headed NOT RUN (non-zero exit, timeout, could not start) is not a clean result;
whatever its audit printed follows. No last `== end:` line: the call itself did not finish,
so neither audit has a result. S4.5's BLIND line (rc 1) means the goal store returned 0
goals: the counts are not clean.
# Fail-open: a failed audit is reported and the scan CONTINUES to S5; one audit's failure
# never stops the other. A filing that times out but lands is self-corrected by
# next-cadence dedup (idempotent).
```

## Phase S4.6: Skill-Reconsolidation Cadence (g-355-07)

The g-115-4215 marker (what the command enforces, and its output fields) and the dated
measurements behind it are in `core/config/rationale/skill-reconsolidation-measurements.md`.
Read it before acting on a non-zero `candidate_count`, or when a member's status must be
resolved by hand.

```
Read the S4.6 section of the call above. FIRST: its first line is the coverage verdict.
"COVERAGE-ONLY: yes" (unknown failure windows, read_errors with rc 2, or no invocations
read), or "no by counts" with a near-0 ceiling_ratio, means this run is a COVERAGE
measurement, not a skill-quality one: report that and route nothing. On a non-zero
candidate count, rerun `py -3 core/scripts/skill-evaluate.py reconsolidation --min-failures 2`
(without --apply and --summary) for the full JSON (diary_coverage.per_agent, failing goals).
# Advisory-only: filed goals REVIEW the skill, never auto-modify it.
```

## Phase S5: Signal Triage and Action

Route signals to the appropriate action based on severity. This is where
observation becomes work.

```
# Single-writer cadence stamp: reaching S5 means the scan ran end-to-end
# (signals were collected in S1-S4) regardless of whether any fired.
# Read by orchestrator Phase 1.5 AND strategic-scan-cadence-check.py (precheck
# 0.5e). ⚠ NOT WRITING IT RE-ARMS THE CADENCE EVERY ITERATION — it does NOT
# disable it (`:139` exit 0 = FIRE when unset; a stale stamp fires too, `:6`).
# This line asserted the opposite until 2026-08-27, measured after the scan
# fired 3x running on deferrals that never reached S5 (guard-3503: reason was
# false, conclusion survives). **SKIPPING THE PHASE BODIES? WRITE THE STAMP
# ANYWAY** — the one irreducible action here. Trace: world/readings/strategic-scan-readings.md.
# Routed through verified-wm-set.sh (write -> read-back -> assert -> retry-once)
# so a silent drop FAILS LOUD instead of re-firing the scan every iteration
# undetected (g-115-1416; the bare write form dropped a stamp 2026-06-13). This
# stays the single writer of the slot (guard-155); the verified wrapper only
# hardens the write mechanism, it does not add a second writer.
echo "\"$(date +%Y-%m-%dT%H:%M:%S)\"" | Bash: verified-wm-set.sh last_strategic_scan

# Sort by severity, cap at strategic_scan.max_signals_per_scan, split, store the
# LOW signals and journal the scan: one command. It files no goal.
echo '<signals JSON list>' | Bash: bash core/scripts/strategic-scan-triage.sh --trigger {scan_trigger}
IF exit 3 (no signals): Output its `line`; Bash: echo "Return to orchestrator"; RETURN
Output its `lines`. (Exit 1 = a write failed: say which, from `writes`.)

# HIGH: for each `high_goals` entry, pick the target aspiration (its `aspiration`,
# else the most relevant active one) and, IF no similar title exists there, file
# its `goal` (add `category` from the aspiration when the goal has none):
    echo '<goal>' | Bash: aspirations-add-goal.sh --source {source} {target_asp.id}
# MEDIUM: IF `scan_context` is non-empty, invoke /create-aspiration from-self
#   with scan_context (Phase E3 picks it up).
# LOW: already stored by the command (`wm-set.sh strategic_scan_signals`), for
#   routine spark Phase R2 and create-aspiration Phase E1.
Bash: echo "Return to orchestrator -- continue to next phase"
```

## Chaining

- **Called by**: `/aspirations` orchestrator (Phase 1.5, conditional)
- **Calls**: `experience-read.sh`, `tree-read.sh`, `reasoning-bank-read.sh`, `aspirations-add-goal.sh --source`, `wm-set.sh`, `strategic-scan-audits.py` (Phases S4.5 + S4.6: `silent-gap-audit.py --apply`, the 4-detector + rb-245 + dedup orphaned-asset audit, then `skill-evaluate.py reconsolidation --apply`, advisory Investigate goals for failing-invocation skills, bounded by g-115-4215), `/create-aspiration` (for MEDIUM signals)
- **Reads**: Aspiration compact data, experience entries, tree summary, reasoning bank, Self, config
- **Writes**: Working memory (`last_strategic_scan`, `strategic_scan_signals`, `portfolio_health_signal` slots), investigation goals (HIGH signals), evolution log
- **Source routing**: All `aspirations-*.sh` calls receive `--source {source}` from the orchestrator

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
The terminal action is `wm-set.sh` (strategic_scan_signals slot) or
`aspirations-add-goal.sh`. Never end with a text summary of signals observed.
