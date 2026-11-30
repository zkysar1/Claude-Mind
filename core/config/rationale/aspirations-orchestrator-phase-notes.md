# Rationale: aspirations Orchestrator Phase Notes (the WHY that moved out of the skill)

Referenced from `.claude/skills/aspirations/SKILL.md`. This skill is loaded again by every
resident after every compaction (g-374-707: the restore hook's ACTION text reads "Re-enter
/aspirations loop"), so each section below is the history, measurement or incident text that used
to sit inline as a comment next to an imperative; the skill keeps the imperative in condensed form
and points here. Text moved verbatim (comment markers removed), so a reader who is surprised by a
phase can still read exactly what its author wrote. The bracketed lead-in names the phase it came
from.

## Why 1a (the grant table) precedes 1b (the board scan) [Autonomous Solution Attempt Protocol]

Why 1a precedes 1b (g-115-3636, measured 2026-07-28): the originating report assumed
grants live ONLY on the board. They do not — `capability-routing.md` carries the full
`grant-001..009` table with provenance, matching, and revocation rules, and the specific
grant that motivated this fix (grant-007, product-repo PR merge, 2026-07-18) was already
materialized there. Grant-RECORDING is working; the defect was that ASAP's four-store
list omits the store the grants are recorded IN. The board scan is the net for the
recording lag, not the primary lookup.

A grant is not a capability — it is a permission that CHANGED at a point in time, so
`capability-before-user.md` and `probe-before-defer.md`, which consult a static
capability catalog, do not catch it. This step is where a standing grant gets seen.
Sibling gate at report time: `guard-1066` (re-verify a pending item's premise before
presenting it to the user).

## Why Phase -1.5 must run alone, and the incident behind it [Phase -1.5]

CRITICAL: Run THIS Bash call alone in its own message. Do NOT batch with
Phase -1.4 (stop-requested check) or Phase -0.5 (loop-active set, heartbeat
tick) into one Bash invocation. Batching makes the gate result return AFTER
the signals are on disk, leaving state=IDLE + loop-active=set + heartbeat=
fresh — exactly the `heartbeat_without_running` desync flagged in
`core/config/session-manifest.yaml`. Other observers (recovery-gate, partner
agents reading team-state, /stop) will mis-classify the agent as alive when
it has been recovered to IDLE.

Canonical incident (2026-05-13, alpha session cbb27ab3): after a hung-
autocompact recovery flipped state RUNNING→IDLE at 05:17, the LLM resumed
via "continue", batched 4 Bash calls into one, and wrote loop-active +
ticked heartbeat AGAINST an IDLE state before noticing. `heartbeat-tick.sh`
now ALSO refuses bare ticks when state=IDLE (defense-in-depth — accepts
`--bypass-state` only from /start), but the LLM-side discipline lives here.

## Why the runner-identity gate exists, self-heals and fails open [Phase -1.45]

The state check ABOVE reads session-state-get.sh → the SHARED agent-level
agent-state file. EVERY session of this agent reads the same "RUNNING" the
real runner wrote, so that check answers "is this AGENT running?", NOT "am I
THE runner?". The loop self-re-enters every iteration via Skill(aspirations).
When two+ terminals run the same agent (e.g. a second /start auto-recovered
during a stale-heartbeat window and took over running-session-id while THIS
session kept looping), the non-runner terminals pass the state check forever
and iterate indefinitely — confusing the real runner with concurrent writes
to shared world/agent state. stop-hook.sh Gate 0 ALLOWS a non-runner to stop,
but nothing ever TELLS it to. This gate is the active eject point.

runner-identity-check.sh compares this session's $MIND_SID (injected into
every Bash call by bash-agent-inject.py) against running-session-id.
  exit 0 = I am the runner, OR ambiguous (fail-open) → CONTINUE
  exit 1 = definite non-runner mismatch              → EJECT
SELF-HEALING: running-session-id holds exactly one SID, so at most one session
passes; when a new session claims runner, the old one ejects on its NEXT
iteration. FAIL-OPEN by design — exit 1 ONLY on a definite mismatch (both SIDs
known and different); any ambiguity (either SID empty) continues, so a
transient-empty running-session-id never kills the legitimate runner.
This is the FIRST and ONLY runner-identity checkpoint needed: because the loop
re-enters through this phase every iteration, one gate here is checked every
cycle. DO NOT scatter additional per-session checks mid-loop — the re-entry
chokepoint already covers all iterations.

## Why Phase -1.4 never self-stops, and where context pressure is handled instead [Phase -1.4]

The loop NEVER self-stops. Only /stop (user command) may set stop-requested;
/stop writes stop-target-mode FIRST, then the signal, so aspirations-graceful-stop
D7 can always read the target mode. Any new caller that sets stop-requested
without writing stop-target-mode will crash D7 by design (fail loud, don't mask).
Context pressure is handled by soft degradation in OTHER phases:
  - Phase 8.8: skips evolution when zone == tight
  - aspirations-select: smaller batches at higher zones
  - aspirations-execute: caps episode chaining by zone (reads context-budget.json)
See core/config/stop-skip-conditions.md — "Context filling up — autocompact
handles it" is explicitly listed as a NON-stop-condition.

## Why the stranded-claim sweep runs unconditionally, only through its wrapper, and never reads silence as clean [Phase -0.5c.1]

Autocompact between aspirations-claim.sh success and Phase 4 start can
leave an in-progress claim with no execution-diary entry — the next
iteration's selector sees the goal as "owned" and skips it, the goal
sits frozen until /felt-sense-checkin (75-goal cadence) catches it.
Runs unconditionally — safe when no goals are claimed (exits 0 with
{scanned: 0}). ITS COST IS NOT CONSTANT, and that sentence alone read as
though it were (g-115-6071): the sweep is O(THIS agent's outstanding
claims), and each foreign-sid claim past the 120m grace costs one REMOTE
round trip. Measured 2026-08-13 — zeta, scanned=1, 1.26s; alpha,
scanned=324 / carrier_checks=307, 215s (the BACKGROUNDED --apply run;
a separate same-day DRY-RUN read 234/249, and pairing that count with this
wall clock inflates per-check cost 31%), and it was killed twice at
the 120s and 150s Bash bounds. Same code, 170x apart, because alpha held 318
claims to everyone else's <=2. The probe is now memoized per (sid,
fresh_minutes) within a run — those 318 carried only SIX distinct sids — so
the read count is bounded by distinct HOLDERS, not by claim count. Read
`carrier_checks` vs `carrier_reads` in the output: their difference is the
saving, and a large `carrier_reads` is the signal that this agent's claim
backlog is the thing to fix, not the sweep.
With --apply: releases the claim, flips status to
pending, clears matching team-state.in_flight. The 5-min stale threshold
guards against race conditions where Phase 4 was just starting.
Unconditional --apply stays CORRECT here (g-115-4004): the sweep now
compares each claim's claimed_by_sid (stamped by aspirations-claim.sh,
g-115-3176) against this process's MIND_SID, so a claim held by another
LIVE INSTANCE of this same agent on another box is KEPT rather than
released — previously "stranded" was inferred from diary activity alone,
so a peer instance's live claim could read as abandoned. Fixed at the root
instead of by adding dry-run-first ceremony to this line; a 120m grace
still prevents a genuinely dead instance from freezing a shared goal.
THE DIARY IS NOT BOX-LOCAL — an earlier version of this comment said it
was, and the correction is load-bearing below: session-manifest.yaml gives
execution-diary.jsonl `sync_tier: continuity` (remote-authoritative,
per-AGENT read-through cache) and its entries carry no session id, so a
peer instance's entries appear here as soon as this box pulls (g-306-132-c).
Direct py -3 invocation (not bash wrapper) — see rb-225/rb-247 for the
Windows bash subprocess hang.
SILENCE IS NEVER A CLEAN NO-OP HERE (g-115-6071). main() emits its entire
result in ONE terminal print immediately before `return 0`, and an awk scan
of its whole body finds ZERO early returns — no `return`, no `sys.exit`, no
`raise SystemExit`. So a genuine scanned=0 run STILL prints its summary, and
a zero-byte result can only mean the run did not finish. That empty result
is byte-indistinguishable from the "safe when no goals are claimed" contract
above, which is why two kills read as clean passes and nothing
reported that stranded claims went unreleased for the whole session.
The wrapper below is the surfacing the goal asked for: the orchestrator used
to discard rc entirely. It prints the summary unchanged on the happy path
and a loud line otherwise — including the rc=0-with-no-output case, which
the rc check alone would miss and which was observed at least once.
INVOKE THE .sh WRAPPER, NEVER THE BARE .py (g-115-6188). The wrapper is a pure
exec passthrough — it sources _paths.sh and execs the same script with "$@" — so
stdout, args and the rc contract above are unchanged. What it adds is the env:
MIND_WORLD/WORLD_PATH come from the per-agent local-paths.conf that ONLY
_paths.sh reads, while STORAGE_BACKEND is set globally in .claude/settings.json.
A bare `py -3` therefore has STORAGE_BACKEND but no mappable world root, so the
sweep takes the own-cloud branch, fails to build the backend, and silently reads
every shard from the LOCAL MIRROR — on the orchestrator hot path, every
iteration, on every agent. Measured: identical args, identical output
shape, `shard_provenance` local-mirror (bare) vs authoritative (wrapper). This
sweep decides whether a claim held by a live peer instance is released, so mirror
data here is exactly the stale input that makes it release a live claim or keep a
dead one. See guard-3864 / rb-7918.

Note (added at move time): the line "Direct py -3 invocation (not bash wrapper) — see rb-225/rb-247 for the Windows bash subprocess hang." above predates g-115-6188 and contradicts the wrapper rule stated later in the same block, so the skill does not carry it; the wrapper is the only invocation.

## Why the Phase-6 spark sentinel has two producers [Phase -0.5c.2 producers]

Consumes the `pending_phase_6_spark` WM slot written by TWO producers:
(1) recurring-close.sh EARLY (line 372/1359, right after OUTCOME
classification, BEFORE the four phases) — deliberate: an aborted close costs
one redundant spark, a lost one is silent. PRESENCE IS NOT
COMPLETION: test a close with achievedCount, never this slot (occ127).
(2) iteration-close.sh do_state_update for NON-recurring deep
completions (g-115-2416 origin — script-enforced parity; the sentinel WRITE
was MOVED from do_verify to do_state_update by g-115-2848 because do_verify's
--outcome is optional and an omission silently no-op'd the write, g-115-2839
— do_verify still emits the in-turn Phase-6 stdout imperative. Previously
Phase 6 for non-recurring deep closes rode on LLM memory alone and drifted,
observed miss g-115-2404). Both producers emit a stdout imperative AND the sentinel;
spark-fire-dedup makes in-turn firing + sentinel consumption idempotent.
Sentinel-lifecycle pattern (rb-428): wm-read → if non-null → action →
clear via `echo null | verified-wm-set.sh`, which reads the slot back (g-115-3698). One-shot; all four clears below.

## Why the spark dedup check takes five flags [Phase -0.5c.2 dedup flags]

Dedup against the fast-stdout-path double-fire (g-115-1203).
recurring-close.sh writes THIS sentinel AND emits a stdout outcome-
aware imperative. On the fast path the LLM already fired
Skill(aspirations-spark) in-turn from that stdout, and aspirations-
spark Step 0.5 recorded the firing via spark-fire-dedup.py. If this
goal was sparked AT/AFTER this sentinel's set_at, this sentinel is a
redundant re-fire — SKIP it and just clear. NOT a strict comparison:
the helper widens the window's LOWER bound by MAX_BG_CLOSE_DURATION_MIN
(currently 15), so a fire up to 15 min BEFORE set_at still counts as
THIS close's consumption. That is deliberate — the in-turn spark fires
at Phase 6 while set_at is written later (bg recurring-close, or Phase 8
for non-recurring), so a proactive fire legitimately predates set_at.
Expect "skip" on a fire that predates set_at by minutes; that is the
designed behavior, not an inversion. On the bg-timeout path
(the LLM never saw the stdout, so no in-turn fire happened) the check
returns "fire" and Phase 6 dispatches normally. Fail-open: on any
error the check prints "fire", so a dedup bug never suppresses spark.
Pipe the wm slot through the pure helper in ONE bash call (the helper
must not spawn `bash wm-*.sh` itself — rb-225/rb-247 hang). Pass the
sentinel's set_at so dedup is CONSUMPTION-BASED, not a fixed window:
the prior 5-min window false-fired when the bg-timeout wall-clock
between the in-turn fire and this check exceeded 5min (g-115-1404 /
rb-1674). Older sentinels without set_at pass empty → fall back to the
(now 60-min, TTL-aligned) window in spark-fire-dedup.py.
Pass `producer` too (g-115-3351). The NON-recurring path normally
writes no sentinel when an in-turn spark already fired
(iteration-close.sh do_state_update probes spark_fired_session first);
this flag backstops that probe failing open: for
producer="nonrecurring-state-update" the window's LOWER bound is
DROPPED, since that gap is the LLM's unbounded Phase-6 span and a
non-recurring goal closes exactly once.
And `occurrence_started_at` (g-115-9998): recurring-close.sh writes no
producer, and its spark can precede the close by an unbounded LLM span
(23-49 min measured), so the floor is this occurrence's CLAIM time, not
set_at - 15 min. Empty (an older sentinel) keeps the bounded window.
--diary-file (g-115-4201): set_at/producer decide WHICH close a fire
belongs to; neither helps when there is NO RECORD, and a fire that was
never recorded returns "fire" forever. Rationale + incident: that
script's `check --help`.
--consumed-at (g-115-13639): the window's upper bound is set_at plus the 60-min TTL,
and a close longer than that fires its spark when the close ENDS, past the bound.
The flag lifts the bound to the moment of consumption (never lowers it), so that
spark still counts and a late consumer does not fire it twice.

## Why a quiescence-cycle fast path exists [Phase -0.5e.0]

Runs BEFORE idle-tick.sh. When the loop quiescence-approves repeatedly under
an UNCHANGED blocker set, each re-entry otherwise re-runs the full precheck/
select/all-blocked/quiescence-gate chain only to re-derive the same "all
blocked, approve, sleep" decision. This fast path re-validates the LAST
gate-approved cycle (same blocker hash, nothing expired, no new work, no
pending blocker signal, under the consecutive-short-circuit cap) and on a HIT
re-sleeps directly WITHOUT loading the heavy skill chain. The script does ALL
the validation: a cheap active_snapshot gate (skips the selector entirely when
not mid-quiescence) THEN a single live blocker-hash recompute. Every path
fails open to a MISS (empty stdout) so a bug here can only fall back to the
normal full cycle, never wrongly short-circuit. Common path (not in
quiescence) is ONE cheap script call returning empty.

## Why the dry-idle cache honors the full backoff curve [Phase -0.5e.0b]

Runs right AFTER the quiescence-cache check (dry and quiescence are mutually
exclusive — _dry_idle.is_dry_state is False whenever quiescence approved) and
BEFORE idle-tick.sh. When the loop is in a persistent DRY trough (zero
executable goals + quiescence denied/na), each re-entry otherwise re-runs the
full precheck/select/create-aspiration/re-select chain only to re-derive
"still dry, sleep the backoff curve". This fast path re-validates the last
dry-idle-tick decision (still dry per the dry_idle signal, goal count
unchanged, no timer elapsed, no pending wake signal, under the
consecutive-short-circuit cap) and on a HIT re-sleeps the SAME dry-curve
backoff directly WITHOUT loading the heavy skill chain. Unlike the quiescence
cache (which caps each short-circuit at 600s for health cadence), the dry cache
honors the full exponential curve (up to 2h) because long sleeps under a
stable-empty queue ARE the point of the dry-idle backoff (Layers 1-3);
soundness comes from capping the emitted sleep at earliest_wake_at (the next
defer/recurring/blocker timer) instead. Every path fails open to a MISS (empty
stdout). Common path (not in a dry trough) is ONE cheap script call (one WM
read, no queue scan) returning empty.

## What the SINGLE ITERATION block used to say about the digest [SINGLE ITERATION]

Body condensed to a digest — Phases 1.5, 3, 4, 4.5, 5, 5.3, 5.5, 5.7, 6,
7, 8, 8-stop, 8.0.5, 8.0.6, 8.1, 8.7, 8.8, 9, 10, 11, 12 all live in
core/config/aspirations-loop-digest.md. Reload cost ~2k tokens vs. ~15k
for the full body. Follow the digest inline.
Bash: load-loop-digest.sh → IF path returned: Read it
The digest is the authoritative per-iteration spec. It covers:
  - Iteration State Variables (7 counters + routine_streaks) — bash gates
    own all writes to loop_state (no LLM mirror; see retirement note above).
  - Phase ordering + skip rules, signal-mutation table, anti-drift rules.
  - LOOP_CONTINUE contract (just Skill('aspirations'); no preceding wm-set).
Edge cases (CREATE_BLOCKER structural JSON, Cognitive Primitives, full
pseudocode for rare fallbacks) live in the relevant sub-skill SKILL.md
files (aspirations-execute, aspirations-all-blocked, etc.) — read those
directly when a branch requires full detail. The digest points you at the
right sub-skill for each phase.

Note (added at move time): the "Reload cost ~2k tokens vs. ~15k" figure above no longer holds: core/config/aspirations-loop-digest.md measured 40296 bytes / 544 lines on 2026-11-30 at c141d7f7a4, so the skill no longer states a reload cost.

## Cross-references

- `core/config/rationale/pending-phase-6-spark-consumer.md` — why the sentinel outlives a backgrounded close, why each clear is read back, why a deep sentinel is never cleared on its TTL alone (its pointer sits inline at Phase -0.5c.2)
- `core/config/rationale/possible-displacement-verdict.md` — why the stranded-claim sweep's possible-displacement verdict is hedged (the block next to Phase -0.5c.1, already extracted)
- `core/config/rationale/owed-close-sentinel.md` — also records g-115-2848 (the sentinel write moved to do_state_update)
- `core/config/rationale/close-phase-skip-causes.md` — also records g-115-1203 (the fast-stdout double-fire)
- `core/config/rationale/start-runner-claim-and-body-fork.md` — also records alpha session cbb27ab3 (Phase -1.5 and Phase -1.45)
- `core/config/rationale/abandoned-claim-lane.md` — also records g-115-6188 (the wrapper rule, Phase -0.5c.1)
- `core/config/rationale/dry-spin-guard.md` — the guard that follows the dry-idle cache (Phase -0.5e.0c)
- `core/config/rationale/deadman-switch.md` — the deadman terminal pair at the end of the skill; carries the 2026-06-21 silent-death incident and the 24h result, and that section was left as it was
- guard-3864 / rb-7918 — the mirror-read rule (Phase -0.5c.1); guard-1066 — premise re-verification at report time; rb-225 / rb-247 — the subprocess hang (Phase -0.5c.2 dedup)
- g-374-707 — the goal this move belongs to
- `.claude/skills/aspirations/SKILL.md` — the consumer of this rationale
