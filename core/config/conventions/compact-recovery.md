# Compact Recovery Convention

Context compaction (autocompact) is normal and expected during long sessions. This convention
defines the full-fidelity recovery protocol for Phase -0.5c of the aspirations loop.

---

## Recovery Chain

```
PreCompact hook → precompact-checkpoint.py saves ALL WM slots to compact-checkpoint.yaml
Stop hook → blocks exit, returns "invoke /aspirations loop"
SessionStart(compact) → postcompact-restore.py injects full state summary into fresh context
Phase -0.5c → compact-restore-slots.sh restores all WM slots from checkpoint
Phase -0.5d → re-reads self.md and program.md (identity context)
Phase -0.5e → resumes blocked-sleep timer if interrupted
```

---

## Runner Liveness (pure mtime)

Liveness is a single file's modification time: `agents/<agent>/session/runner-heartbeat`.
No content comparison, no identity gate, no cross-file match. If the mtime
is within `runner_heartbeat.stale_minutes`, the runner is alive.

### Writers

All three callers invoke `core/scripts/heartbeat-tick.sh`, which calls
`touch runner-heartbeat`:

| Caller | Cadence |
|---|---|
| `/start` IDLE Step 3 and Phase C8 | Once at seed, before `state=RUNNING` |
| aspirations/SKILL.md Phase -0.5 | Once per loop iteration |
| `core/scripts/interruptible-sleep.sh` | Every 60s inside the wait loop |

The interruptible-sleep tick is what makes pure mtime work during B7 waits:
the 1800s cap sleep would otherwise let mtime cross the 30-minute stale
threshold and trip recovery-gate. Ticking every 60s keeps mtime fresh.

### Freshness probe

`core/scripts/heartbeat-stale.sh` emits one of:

- `fresh` — mtime within threshold.
- `stale` — mtime older than threshold OR file missing. Runner presumed
  crashed; recovery-gate.sh Condition 2 fires.

### Why this survives autocompact

Autocompact rotates Claude Code's session-id and reruns the SessionStart
hooks. `session-save-id.sh` rewrites `running-session-id` to the new SID.
`heartbeat-tick.sh` is called from the next Phase -0.5 or (during a wait)
from interruptible-sleep's 60s tick — advancing the mtime within the
threshold. No content match is required, so there is no way for the new
SID write to be "wrong" at the heartbeat layer.

### Incident reference

2026-04-21 dual alpha+bravo RUNNING→IDLE demote after ~8h of
autonomous operation. Both agents survived many prior autocompacts
because Tier-A background jobs (long-running sessions, batch processor
runs, inference servers) held `recovery-gate.sh` Condition 4 in the suppressing
state. When the agents first entered B7 all-blocked waits and their
background jobs drained, Condition 4 flipped to permitting and a latent
heartbeat-content desync (produced by every post-compact SID rewrite)
became fatal — `heartbeat-stale.sh` returned `orphaned`, recovery-gate
treated it as stale, and live runners got demoted on the next SessionStart.

The fix has two parts that together remove the failure mode:

1. `interruptible-sleep.sh` ticks the heartbeat every 60s during waits,
   so mtime never ages past the threshold.
2. The heartbeat probe was reduced to pure mtime, removing the
   content-comparison path that produced the latent `orphaned` verdict
   in the first place.

An earlier iteration added a `runner-token` UUID as a session-id-independent
content comparison. It worked but was strictly more moving parts than pure
mtime + the 60s tick, and was removed 2026-04-21 after verification that
pure mtime handles every real scenario.

---

## Recovery-gate source matching

`recovery-gate.sh` is registered on the default SessionStart hook (no
matcher), so it fires on every SessionStart event — including `compact`,
`resume`, `startup`, and `clear`. But only `startup` and `clear` are
FRESH sessions in the crash-detection sense. `compact` and `resume`
are CONTINUATIONS of an existing session whose runner was not crashed;
it was paused by the platform (autocompact) or by the user
(`claude --resume`).

### Behavior

At the top of `recovery-gate.sh`, before the per-agent iteration — the
script reads the SessionStart payload from stdin (JSON, fields include
`source`) and branches on source:

| Source | Action |
|---|---|
| `compact` | Log `[recovery-gate] source=compact -- continuation, skipping gate`, exit 0 |
| `resume`  | Log `[recovery-gate] source=resume -- continuation, skipping gate`, exit 0 |
| `startup` | Proceed to per-agent 4-condition AND gate |
| `clear`   | Proceed to per-agent 4-condition AND gate |
| empty / missing / parse error / tty stdin / python unavailable | SOURCE is empty string → case falls through → gate runs (fail-open default) |

### Why this is not a 5th condition

The "WHY NO PID-LIVENESS CHECK" block in `recovery-gate.sh` explicitly
rejects a 5th liveness condition because a fallible probe would
systematically mis-report DEAD and auto-recover healthy sessions. The
source gate is categorically different:

- It is a **pre-filter on intent**, not a liveness probe. The 4-condition
  AND gate remains the sole crash-detection logic.
- It fails open (empty stdin / parse error → run the full gate), so any
  failure mode is strictly more permissive than today, never less.
- It does not touch the liveness signal (heartbeat mtime) — the gate's
  canonical signal remains untouched.

### Residual case (rb-432@ayoai-mind)

A conceptual signal-level ambiguity remains: a `startup`-sourced session
(user pastes a prior session's summary into a fresh `claude`) whose
heartbeat has legitimately aged past the 30-min stale threshold is still
indistinguishable from a crashed runner. The source gate does NOT close
this — by design, because a fresh `claude` genuinely IS a new terminal
and the gate's crash-detection is appropriate. The 60s `interruptible-sleep`
tick makes this window very hard to hit during active operation. If it
ever does bite, `/start <agent> --recover` remains the canonical resume
path. See `world/reasoning-bank.jsonl` rb-432@ayoai-mind for the full trace.

---

## Phase -0.5c Protocol

When `agents/<agent>/session/compact-checkpoint.yaml` EXISTS:

### Step 1: Full Slot Restoration
```bash
Bash: compact-restore-slots.sh
```

This script:
- Reads `all_slots` from the checkpoint (ALL WM slots, including dynamic ones)
- Restores each non-null slot to working memory with merge logic:
  - **Array slots**: extend (don't overwrite) — prevents losing items added after checkpoint
  - **Map slots**: merge keys (checkpoint values take precedence for non-null keys)
  - **Scalar slots**: direct overwrite with checkpoint value
- Restores `slot_meta` timestamps for age tracking accuracy
- Restores top-level WM keys: `goals_completed_this_session`, `aspiration_touched_last`, `last_goal_category`
- **Skip list**: `archived_context` (stale by definition after compaction)
- Outputs a summary of what was restored

### Step 2: Encoding Queue Processing
Process the encoding queue with budget `min(5, queue_length)`:
- This is a lightweight mid-session encoding pass, not full consolidation
- Violations and high-surprise items get priority
- Items not processed remain in the queue for session-end consolidation

### Step 3: Cleanup
Nothing to do by hand: `compact-restore-slots.py` deletes `compact-checkpoint.yaml` on
every clean path (stale-skip, empty-checkpoint, restored-clean) and keeps it on the
wm-uninitialized error exit, so the next iteration retries (g-115-962).

---

## What Gets Checkpointed

The precompact hook (`precompact-checkpoint.py`) saves:

| Field | Source | Purpose |
|-------|--------|---------|
| `all_slots` | Full `slots` dict from WM | ALL slot types including dynamic ones |
| `slot_meta` | WM `slot_meta` dict | Slot age/activity tracking |
| `encoding_queue` | Top-level WM key | Items pending tree encoding; a value that is no list is kept as one item |
| `prior_encoding_items` | Accumulated across compactions | Multi-compaction item preservation |
| `goals_completed_this_session` | Top-level WM key | Session progress tracking |
| `aspiration_touched_last` | Top-level WM key | Loop continuity |
| `last_goal_category` | Top-level WM key | Context coherence scoring |
| `retrieval_manifest` | Extracted from `active_context` | Phase 4.26 utilization feedback |
| `blocked_sleep_until` | Slot value | Sleep timer recovery |
| `pending_agents_count` | From `pending-agents.yaml` | Background agent awareness |

Legacy keys (`active_context`, `micro_hypotheses`, `knowledge_debt`, `known_blockers`) are
also included for backward compatibility with older Phase -0.5c implementations.

The store takes any value for all but two slots, so nothing a Mind stored may cost it the
checkpoint: a sentence where a map belongs is saved as it is, and a lone surrogate (half an
emoji) goes through the pure-Python dumper, because libyaml's refuses it (g-378-20010). An
older checkpoint that can't be read gives way to the new one, which then counts from 1.

---

## Boundary Primer and Placement Log (g-353-144)

A compaction that lands inside a goal loses that goal's working context; one at the iteration boundary
loses nothing, because `do_productivity_check` has deleted the iteration checkpoint and every write is
already in a store. The agent cannot trigger a compaction, so the only lever is where it lands. Three
pieces serve that, all fail-open and none a gate (`core/scripts/compaction_primer.py`):

| Piece | Where it runs | What it does |
|-------|---------------|--------------|
| Primer | `compaction-primer.sh arm`, from `iteration-close.sh` `do_productivity_check`, above the ITERATION COMPLETE imperative | When `session/context-budget.json` is fresh (10 minutes) and reads zone `tight`, writes `session/compaction-primer.json` (`armed_at`, `expires_at` 45 minutes on, `zone`, `pct_to_autocompact`, `headroom_tokens`), prints one line and appends one diary entry. A fresh non-tight reading, an expired flag and the next compaction remove it. A stale or unreadable budget changes nothing. |
| Placement row | `record_compaction`, called by `precompact-checkpoint.py` after its checkpoint write, or when that write fails | Appends one row per compaction to `session/compaction-placement.jsonl`: `mid_goal` (true when the iteration checkpoint names a goal, false when none exists, null when it is unreadable), `role` (reducer, or worker when the checkpoint lives under `sessions/<sid>/`), `primer_armed`, the budget reading. Only the reducer's compaction removes the flag. |
| Report | `compaction-primer.sh report [--since T] [--until T] [--role reducer, worker or all]` | The share of compactions that landed mid-goal over `[since, until)`; unknown rows stay out of the denominator. This is the before/after measurement of g-353-144 outcome 2. |

The flag's consumer is the `compaction_primer_bonus` criterion in `goal-selector.py` (g-353-144 unit 2). On
the reducer only (`reducer_selection_policy.role_of`, both signals), while `live_flag()` reads the flag
unexpired, a goal whose record says `outcome_class: routine` scores 1.0 and one with `estimated_seconds` of
300 or less scores 0.5, times the criterion's weight; every other goal, every Body and every run with no flag
scores 0.0. It is a bonus and never a filter. An LLM-side deviation from the scorer's ranking is an audited
override, so nothing the primer prints tells the model to pick another goal. The weight lives in meta (one
source, rb-215@ayoai-mind): a live meta without the key has the term OFF, setting it is the activation (size it against
the live saturation penalties with `scorer-criterion-contribution-probe` first, guard-5601@ayoai-mind, and record the time
on g-353-144, since the after window of outcome 2 starts there), and weight 0 is the kill-switch.

**Never write `compact-checkpoint.yaml` at the boundary.** Phase -0.5c, the entry battery and the stop hook
read that file's EXISTENCE as "a compaction just happened", so a boundary write is consumed at the next
entry like a real one: slot restoration, an encoding-queue pass of up to five items, then deletion. PreCompact
already snapshots all slots at the moment of compaction. **Never write a stop signal** (guard-3479@ayoai-mind), and keep the flag expiring: a
throttle and a relief valve driven by the same variable settle at a fixed point where neither moves
(rb-10281@ayoai-mind).

---

## What Gets Injected into Context

The postcompact restore (`postcompact-restore.py`) prints to stdout:
- **Full active context summary** (no truncation)
- **Loop state** counters (goals_completed, productive_goals, evolutions, etc.)
- **Goals completed this session** (list)
- **Encoding queue** (up to 10 items with scores and targets)
- **All unresolved blockers** (full details)
- **Additional slot state** (strategy, hypothesis, conclusions, sensory buffer, episode chain, domain data)
- **Retrieval manifest** (nodes loaded, deliberation state, utilization feedback status)
- **Execution diary** (last 10 entries — decision points, failures, findings)
- **Reasoning snapshot** (pre-compaction synthesis if available)
- **Pending agents**, **blocked-sleep** warnings
- **Identity reminder** + **action directive**

Without a readable checkpoint a shorter text takes its place ("degraded"): what is missing or could not be
shown, the re-arm, the in-flight goal when one is recorded, the kept lines, the action directive. A resident
(the Zak-Code harness) gets it after every such compaction, because its harness replays no skill text; Claude
Code gets it when a goal is in flight or the checkpoint is there and could not be shown.

While a graceful stop of this session is asked for or half done, the text names the stop instead (g-378-20010):
where it stands, its one next call (`Skill(aspirations-graceful-stop)` with `args='--resume'`) and the kept
lines. Nothing of the loop: `iteration-open.sh` opens a round without a look at the stop, and the re-arm is
refused once D1 has set IDLE. Both loops get it; `stop_in_progress.py` `restore_text_for` decides. After D6,
which removes `running-session-id`, the hook prints nothing and the stop hook names the steps that are left.

That list is the reducer's banner. A **worker Body** (a session that forked
`sessions/<SID>/working-memory.yaml`) gets a shorter one instead (g-375-04):
its binding (agent, SID, role and state from `body-manifest.yaml`, session
dir, working-memory path, the agent's own `self.md`), the in-flight goal from
its own iteration checkpoint, and the worker-loop re-entry. It carries none of
the reducer's sections: not the `<<autonomous-loop-dynamic>>` re-arm, which a
worker must never arm; not the `/aspirations` re-entry; and not the agent-wide
execution diary or reasoning snapshot, which belong to the reducer or another
session on the box. It does not need `compact-checkpoint.yaml`.

A **reader or assistant session** (an observer: it holds no `running-session-id` of its own and
forked no working memory) gets a third, bounded banner from
`postcompact-observer-restore.py` (g-115-6125): its binding (agent, SID, mode, agent state, Self
path), its mode contract lifted from `core/config/modes/<mode>.md`, and a directive to run three
fixed read-only reads (Self, the reasoning-bank recency window, and the CRITICAL guardrail core via
`guardrail-manifest.sh --critical-only`). It is printed only to a session whose own mode is
`reader` or `assistant`, and carries no runner imperative, no in-flight goal and no loop re-entry.
`postcompact-restore.sh` reaches it only from the branch where its runner guard declines a
session, so the guard is unchanged. Why, and the cost bound:
`core/config/rationale/observer-compact-reprime.md`.

The in-flight goal block checks the anchored goal's live status. A terminal goal
prints **STALE ANCHOR** (ignore it, select fresh work), except on the reducer when
the execution diary shows `iteration-close --phase verify` ran for it and the
productivity-check's `phase_end` did not follow. Then it prints **CLOSE OWED**,
naming the close phases with no `phase_end` after that verify and sending the
reader to finish the close before selecting (g-115-5048; guard-7366@ayoai-mind, guard-4245@ayoai-mind).
Verify marks the goal terminal before state-update, learning-gate and the
productivity-check run, and the checkpoint's `phase` is the selection stamp, so
the diary is the record of how far the close got (`_close_tail_owed`; a test pins
its phase names to `iteration-close.sh`). The diary cannot say whether a phase is
still running, so the banner sends the reader to `proc-match.sh iteration-close` and
`recurring-close` first: each phase is its own, often backgrounded, process, and
re-running one that already finished sweeps a partner's uncommitted edit into the
commit (rb-1906@ayoai-mind, guard-2638@ayoai-mind). The probe reads the bound agent's own diary only: a goal
pulled from a sibling closes under the owner's `MIND_AGENT`, so its phase rows go to
the owner's diary and the anchor keeps STALE ANCHOR.

---

## Durable Records That Narrate Earlier Steps

A compaction leaves claims, not evidence: the summary says what a source said, what was read
when and what a count was, and only a tool result in THIS context shows it still holds
(`verify-before-assuming.md`, "Post-Insertion Verification" 3). A durable record (evidence file,
knowledge node, goal note) that narrates earlier steps stays a draft until each such sentence is
traced, and nothing cites it before:

1. List the sentences that assert a quote, a count and what it counts, a read and when, a
   negative ("no log line was read") or the state of something outside the repo.
2. Name the output in this context that states each. None: re-read the source this turn, cut
   the sentence, or tag it unverified.
3. Read the named sources in one parallel batch, then Edit. Re-reading the draft proves nothing:
   it reads as you meant it.

Measured on the session transcript (g-115-12539; rows between `compact_boundary` and the write,
guard-6730@ayoai-mind), two cases. An evidence file: a correction pass made 14 edits in 57 seconds and
changed or removed no figure; the defects sat in the words around the figures: a paraphrase
presented as a quotation, a list headed "all fields" that left one out, read order and timing,
negatives no source backed. A knowledge node: "a third X" with no record behind the ordinal. The
first write came 32 minutes after one boundary and 2 minutes before the next, the second 13
minutes after one. Not established: that a summary was the source of any of them, so this is not
a post-compaction ritual; run it on any record that narrates earlier steps. The probe that
settles the mechanism is replaying one case with the pass applied and counting the defects. The
same shape without a compaction: rb-12990@ayoai-mind.

---

## Execution Diary Integration

The execution diary (`agents/<agent>/session/execution-diary.jsonl`) is an append-only breadcrumb
trail that survives compaction (it's on disk, not in context). The postcompact restore reads
the last 10 entries and includes them in the injected message.

Entry types: `decision`, `failure`, `finding`, `approach_change`, `observation`, `state_update`

Script: `execution-diary.sh append|read|summary|trim`

Call sites (where the framework feeds the diary):
- `aspirations-verify` — after each Q1/Q2/Q3 outcome and after standard-check pass/fail
- `aspirations-execute` — at episode-chain retries, recovery successes, provisioning
  attempts, and contradiction detections

---

## Iteration Checkpoint `phase_progress` Field (Sub-Phase Resume Protocol)

`agents/<agent>/session/iteration-checkpoint.json` has an optional `phase_progress` dict that
records sub-phase completion granularity. When verification is interrupted mid-phase
(autocompact, graceful stop), the Graceful Stop Handler reads `phase_progress` and passes
it to the re-invoked verify as `prior_checks`, letting verify skip checks that already passed.

### Shape

```json
"phase_progress": {
  "q1_passed": true,
  "q1_artifact": "path/to/artifact",
  "q2_passed": true,
  "q2_failure_mode_checked": "short description",
  "q3_scope": "unit" | "integration",
  "standard_checks_passed": "<N>/<total>"
}
```

All keys are optional. Older readers that ignore `phase_progress` still function.

### Writer

`aspirations-verify` writes each key in-place via `jq` as the corresponding check passes:
- After Q1 EVIDENCE passes: `q1_passed` + `q1_artifact`, the artifact THIS execution
  produced. `iteration-close.sh --phase verify` copies `phase_progress` onto the goal
  verbatim as `verify_verdict`, so a path left by an earlier run is stamped as this
  close's evidence. `verify-preflight.sh` warns when a passed `--artifact` was last
  modified before the unit's claim (`selected_at`); it answers age, not correctness,
  and a pair written by hand is checked only through the same file passed as `--artifact`.
- After Q2 NEGATIVE CHECK passes: `q2_passed` + `q2_failure_mode_checked`
- After Q3 INTEGRATION SCOPE assessed: `q3_scope`
- After standard checks evaluated: `standard_checks_passed`

### Reader

Phase -1.4 Graceful Stop Handler (`.claude/skills/aspirations/SKILL.md`) reads
`checkpoint.phase_progress` and threads it into the re-invoked verify:

```
prior_checks = checkpoint.phase_progress or {}
Skill(aspirations-verify) with: goal, result, checkpoint.source, prior_checks
```

### Invariant

The iteration checkpoint is deleted at `LOOP_CONTINUE` when an iteration completes cleanly,
so `phase_progress` auto-cleans on any successful iteration. No separate reset is needed.

---

## Reasoning Snapshot Integration

When context enters the tight zone (as defined by
`core/scripts/context-budget-status.py` `classify_zone` — distance-to-autocompact,
not raw usage), the LLM proactively writes a synthesis to
`agents/<agent>/session/reasoning-snapshot.yaml`. Before writing, `Bash: bash
core/scripts/context-budget-banner.sh` and quote its output in the reasoning
so the snapshot's trigger is evidence-based. This captures the LLM's own
understanding of:
- Current goal and approach
- Tried-and-failed approaches
- Current theory and next step
- Key decisions this session
- Emerging patterns

Script: `reasoning-snapshot.sh write|read|clear`

The postcompact restore reads this file and includes it. This is higher fidelity than WM
slots alone because it's the LLM's synthesized understanding, not just structured data.

### Framework-Forced Write Sites

In addition to the LLM's proactive tight-zone trigger (see `core/scripts/context-budget-status.py`
`classify_zone` for the current threshold), the framework forces a snapshot write at
two known risk boundaries. Both use the same stdin-JSON protocol and set a `trigger` key
to distinguish forced writes from proactive ones:

- **Before Phase 5 verify** (`.claude/skills/aspirations/SKILL.md`, before `Skill(aspirations-verify)`):
  `trigger: "pre-verify-auto"`. Captures approach/theory/next-step so an autocompact mid-verify
  still has a fresh synthesis in the injected postcompact context.
- **Before graceful-stop re-invoke** (`.claude/skills/aspirations/SKILL.md` Phase -1.4, before
  the `Skill(aspirations-verify)` re-invoke): `trigger: "pre-stop-resume-auto"`. Captures the
  phase being re-entered and the `prior_checks` being respected.

These are additive to the proactive trigger, not a replacement.

### Vivid Episodic Observations (Texture Preservation)

Alongside the structured fields (approach, theory, decisions, emerging patterns),
also write any **vivid episodic observations** freely into the snapshot — the
qualitative texture of what you were working on that pure bullet-point summaries
strip out. These are high-value for user communication and not captured
elsewhere. Think: specific identifiers (unit IDs, cadences, filenames,
timestamps), your affective reaction ("felt like a zombie", "almost rhythmic",
"surprisingly fast"), and any communicative impulse ("I wanted to show the user
X"). One sentence per observation is fine; aim for 3–10 across a session.

The failure mode this addresses: after autocompact, the agent remembers the
bullet points ("I shipped movement.py") but loses the texture ("unit 2979 at
750ms cadence looked almost rhythmic; I wanted to flag it as a possible
zombie-loop variant"). Tree nodes and experience archives recover the *facts*
but not the *feel*, and the feel is often what the user wants when asking
"how's it going?" — so the snapshot is the right home for it, because the
postcompact restore surfaces it directly into the next session's context.

---

## Boot Whitelist

These files in `agents/<agent>/session/` MUST survive boot Phase -1.5 cleanup:
- `execution-diary.jsonl`
- `reasoning-snapshot.yaml`

A third entry, `execution-diary-session-*.jsonl` ("archived diaries from prior
sessions"), was removed 2026-08-06 (zeta, uname -r
6.8.0-136-generic; g-328-46): **no code anywhere produces that filename**, so the
whitelist was protecting a file class that cannot exist. Measured — 0 such files on
this box against a positive control of 7 live `execution-diary.jsonl`; the diary is
never renamed or session-scoped, and its retention is age-based trimming
(`execution-diary.sh trim --hours 8` from `iteration-close.sh`). The authoritative
registry for `session/` files is `core/config/session-manifest.yaml`, which lists
`execution-diary.jsonl` and never listed the archived pattern. See the NOT
IMPLEMENTED note in `handoff-working-memory.md` for the full measurement.
