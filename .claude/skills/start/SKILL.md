---
name: start
description: "Creates or resumes an agent in reader (read-only), assistant (user-directed), or autonomous mode (perpetual loop), initializing new agents (Self, program, paths, aspirations, curriculum) and transitioning existing ones. USER-ONLY: the user types /start {agent-name} [--mode {mode}]; Claude must NEVER invoke it. Enforces the one-autonomous-session-per-agent invariant and supports observer sessions alongside running loops. Unbound start (g-377-81): before the session binding exists, a perception frame gets no reaction line and no tool call; the start is the unit in hand, decision=ignore implicit until the loop is RUNNING."
triggers:
  - "/start"
disable-model-invocation: true
minimum_mode: any
conventions: [session-state, curriculum]
revision_id: "skill-bootstrap-start-3fc46d"
previous_revision_id: null
---

# /start — Start or Resume Agent

USER-ONLY COMMAND. Claude must NEVER invoke this skill.

## Syntax

```
/start <agent-name>                    # Default: autonomous (backward compat)
/start <agent-name> --mode reader      # Read-only knowledge access
/start <agent-name> --mode assistant   # User-directed learning
/start <agent-name> --mode autonomous  # Full perpetual loop (same as no flag)
/start <agent-name> --reducer-only     # Refuse the automatic second-body join on rc=4
```

# Rationale: core/config/rationale/start-preflight-and-recovery.md — The body role is DERIVED, not declared (user direc

On resume (agent already exists):
```
/start                                 # Resume in current mode
/start --mode <mode>                   # Switch mode and resume
```

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

**Step 0.5: Parse Mode + Recovery Flags** — Extract the following from positional arguments:

- `--mode <reader|assistant|autonomous>`: default `autonomous` when omitted, on every path.
- `--recover`: set `recover = true` to run Step 0.7's crashed-runner cleanup (RUNNING only; fails loud otherwise).
- `--force`: set `force = true` to bypass Step 0.7's liveness precondition. No effect outside recovery.
- `--body` (with or without a value): REMOVED. It is a HARD ERROR, never silently ignored; display exactly: "`--body` was removed — the body role is always DERIVED: a bare `/start <agent>` auto-joins as a worker whenever a live reducer holds the claim elsewhere (rc=4). Use `--reducer-only` to refuse the auto-join."
- `--reducer-only`: set `reducer_only = true`; read ONLY at the ACQUIRE_RC=4 branch below, which then refuses the worker-join and shows the holder-naming refusal.
- `--override-output-style <justification>`: a non-empty justification lets Step 0.6 proceed; C7.7 passes it to `output-style-gate.sh --override`.
# Rationale (WHY each flag): core/config/rationale/start-preflight-and-recovery.md

The flag parser must run flag extraction BEFORE positional extraction so `/start --recover` (no agent name) binds to the current session's agent rather than being misinterpreted as `/start <agent-name=--recover>`.

**Step 0.6: Output-style preflight (autonomous mode only)** — When the parsed mode is `autonomous` (the default), read `.claude/settings.local.json` for the active `outputStyle` and warn the user IMMEDIATELY if it's set to `Explanatory`. The C7.7 Layer-B gate fires the same check later, but only AFTER all the long Phase A/B/C work (path prompts, permissions, init-mind, conventions, The Program, identity). Failing at C7.7 wastes ~30+ min of user investment. This preflight surfaces the collision before any state mutation.

Bash: `$(command -v py >/dev/null && echo "py -3" || echo python3) -c "import json,pathlib;p=pathlib.Path('.claude/settings.local.json');s=(json.loads(p.read_text(encoding='utf-8')).get('outputStyle') or '').strip().lower() if p.exists() else '';print(s)" 2>/dev/null`

(`py` is Windows-only; bare `py -3` died rc=127 on the first Linux deployment, 2026-08-24. py preferred where present — Windows `python3` can be the Store stub.)

IF the output is `explanatory`: print the following warning and STOP (do not proceed to Step 0.7 or Step 1):

```
⚠ OUTPUT-STYLE PREFLIGHT WARNING

You requested autonomous mode but the active output style is Explanatory.
This combination is a documented loop killer (rb-629, guard-454,
.claude/rules/return-protocol.md): Explanatory mandates trailing
"✶ Insight" blocks that land AFTER the terminal Skill(aspirations)
call as text, ending the turn and killing the loop.

The Layer-B gate at C7.7 would refuse this combination anyway, but
that's after ~30 min of path/identity/Program setup. Bailing early.

Switch with /output-style default (or any non-Explanatory style),
then re-issue /start <agent>. Or re-issue with
--override-output-style "<justification>" to audit-log and proceed.
```

IF the user re-issues with `--override-output-style "<justification>"`, accept and proceed to Step 0.7 (the override is re-validated and audit-logged by the C7.7 gate). Other output styles (default, concise, etc.) pass this preflight.

Fail-open: if the file or `outputStyle` key is absent, or `py -3` is unavailable, proceed silently — the C7.7 gate is the safety net.

**Step 0.7: Recovery Branch (only if `recover = true`)** — Runs BEFORE Step 1's state check so recovery can rewrite the state before Step 1 reads it.

Preconditions (all must hold, else fail loud — do NOT change any state):

1. Current agent-state is RUNNING (`MIND_AGENT=<agent-name> bash core/scripts/session-state-get.sh` returns `RUNNING`). If IDLE or UNINITIALIZED, there is nothing to recover — print "Nothing to recover: agent-state is <STATE>" and exit.

2. **Runner is structurally dead per the 6-condition liveness gate** OR `force = true`.

   Bash: `MIND_AGENT=<agent-name> bash core/scripts/runner-dead-check.sh`

# Rationale: core/config/rationale/start-preflight-and-recovery.md — The helper checks 6 signals (state == RUNNING, hea


   **IF exit code 0**: proceed to cleanup below.

   **IF exit code 2**: print "Refusing to recover: `runner-dead-check.sh`
   returned script error (rc=2). Investigate the helper and its sub-probes
   (`heartbeat-stale.sh`, `runner-recent-block.sh`, `session-signal-exists.sh`,
   `background-jobs.sh`) before retrying." and exit without state changes.

   **IF exit code 1 AND `force = false`**: print the stderr text from the
   helper (it lists which liveness signals are still positive), then:

   ```
   Refusing to recover: <agent-name> appears alive (one or more liveness signals positive).

   If another window is running the autonomous loop, /stop <agent-name> from that
   terminal first, then /start <agent-name> --recover here.

   If you just want to observe or assist without taking over the runner role:
     /start <agent-name> --mode reader
     /start <agent-name> --mode assistant

   To force recovery anyway (CLOBBERS in-flight work — only when you know the
   live signal is itself stale): /start <agent-name> --recover --force
   ```

   and exit without state changes.

   **IF exit code 1 AND `force = true`**: print "FORCING recovery despite live
   signals (--force):" followed by the helper's stderr per-condition list, then
   append the JSON audit record with the race-safe locked append below:

   ```bash
   AGENT_NAME="<agent-name>" HELPER_JSON='<full stdout JSON from runner-dead-check.sh>' py -3 -c "
   import json, os, sys, datetime
   sys.path.insert(0, 'core/scripts')
   from _fileops import locked_append_jsonl
   from _paths import agent_dir
   record = json.loads(os.environ['HELPER_JSON'])
   record.update({
       'timestamp': datetime.datetime.now().strftime('%Y-%m-%dT%H:%M:%S'),
       'agent':     os.environ['AGENT_NAME'],
       'trigger':   '/start --recover --force',
   })
   locked_append_jsonl(
       agent_dir(os.environ['AGENT_NAME']) / 'session/recovery-force-audit.jsonl',
       record,
   )
   "
   ```

   # Rationale (WHY locked_append + WHY 6-condition gate): core/config/rationale/start-recovery-ceremony.md
   Then proceed to cleanup.

**Both Step 1's `session-state-get.sh` call and the `runner-dead-check.sh` helper MUST use the explicit `MIND_AGENT=<agent-name>` prefix.** Step 0.7 runs BEFORE the session-binding rewrite in the IDLE branch Step 0, so `.active-agent-<SID>` may not exist or may point at a different agent. Without the prefix the scripts fall back to `_paths.sh`'s first-available-conf loop and would probe the wrong agent.

If preconditions pass, run cleanup in order. Recovery is **manifest-driven** —
the authoritative list of files to clear lives in `core/config/session-manifest.yaml`
(see `core/config/conventions/session-state.md` → "Session File Manifest").
Adding a new transient session file ONLY requires an entry in that YAML; this
recovery block picks it up automatically.

# Rationale (WHY state-set-first ordering): core/config/rationale/start-recovery-ceremony.md
- Bash: `MIND_AGENT=<agent-name> bash core/scripts/session-state-set.sh IDLE`

  If `session-state-set.sh` exits non-zero, fail loud — do NOT fall through.
  A failed state-set is recoverable on next SessionStart because manifest-
  clear has not yet fired (observer signals + SID still present, state still
  RUNNING — a normal RUNNING state).
  Output: "ERROR: Failed to set agent-state to IDLE. Manifest-clear was
   SKIPPED to avoid half-recovered zombie. Investigate agents/<agent-name>/session/agent-state
   directly before retrying." DONE.

- Bash: `MIND_AGENT=<agent-name> bash core/scripts/runner-claim.sh release --agent <agent-name> || true`
  MUST run BEFORE manifest-clear, which deletes the OLD `runner-token` this
  release needs. Token-conditional, idempotent and fail-open (`|| true`).

- Bash: `MIND_AGENT=<agent-name> bash core/scripts/session-manifest-clear.sh`
  Clears every `recovery_action: clear` session file, including the three
  signal files (`stop-requested`, `stop-loop`, `loop-active`) — no separate
  `session-signal-clear.sh` calls. Runs only AFTER state-set IDLE succeeded.
# Rationale (WHY release-then-clear): core/config/rationale/start-preflight-and-recovery.md

- Bash: `rm -f "agents/<agent-name>/session/recovery-failure-count" "agents/<agent-name>/session/recovery-failed-permanent" 2>/dev/null || true`
# Rationale: core/config/rationale/start-preflight-and-recovery.md — Manual override: clear the recovery-circuit-breake

- On success: Output: "Recovered crashed runner session. Cleared stale signals and session files (manifest-driven). Proceeding with normal start."

Fall through to Step 1 — state is now IDLE, which routes to the IDLE branch below (which respects `--mode`, default autonomous). This reuses existing cleanup semantics instead of duplicating them.

**Authorization note**: `/start --recover` is the third authorized caller of `session-state-set.sh` alongside the existing `/start` (IDLE → RUNNING) and `/stop` (RUNNING → IDLE) paths. The cleanup above is a targeted /start sub-path; see `.claude/rules/user-interaction.md` Script-Level Restrictions.

**Step 1: Check Requested Agent's State** — The agent name comes from the `/start <name>` argument.
Check THIS agent's state specifically:

Bash: `MIND_AGENT=<agent-name> bash core/scripts/session-state-get.sh`


**Step 1.5: UNINITIALIZED Drift-Warning Probe** — Defensive check for the
inlined-helper drift class: when Step 1 returns `UNINITIALIZED`, the agent dir
might genuinely not exist OR `session-state-get.sh` might carry a stale inlined
`_APD` constant relative to `_paths.sh`. Probe before trusting the verdict:

```bash
IF state == "UNINITIALIZED":
    Bash: test -f "agents/<agent-name>/session/agent-state" && cat "agents/<agent-name>/session/agent-state"
    IF the file exists AND contents trim to "IDLE" or "RUNNING":
        Print the diagnostic below and STOP. Do NOT proceed to the
        UNINITIALIZED branch — that would re-initialize a fully working
        agent and lose all per-agent state.

        ⚠ /start drift-warning: state-get returned UNINITIALIZED but
        agents/<agent-name>/session/agent-state on disk is <X>.

        Suspected inlined-helper drift on AGENTS_PARENT_DIR (_APD).
        The files that inline that constant for latency (see CLAUDE.md
        "Agent-dir Resolution") are the SITES of the sync checker, which
        names each one that has drifted.

        Investigate:
          py -3 core/scripts/check-agents-parent-dir-sync.py
          git diff --stat -- core/scripts/session-state-get.sh core/scripts/_paths.sh
          git show HEAD:core/scripts/session-state-get.sh | grep _APD

        Reconcile working tree to HEAD before retrying /start.

        DONE.
    ELSE (file missing, empty, or other content):
        Fall through to the UNINITIALIZED branch — genuine first-run or
        wiped state.
```

# Rationale: core/config/rationale/start-preflight-and-recovery.md — This is the Layer-A tactical defense (loud diagnos

## Behavior by Current State

### RUNNING (agent-state contains "RUNNING")


Branch on the **requested mode** (parsed in Step 0.5):

#### RUNNING + requested mode is `autonomous` (or no `--mode` flag)

Two scenarios produce RUNNING-on-disk:
  1. **Live runner** — another terminal is actively running the loop. This
     second terminal JOINS it as a Worker Body; it never ends at a refusal.
  2. **Zombie** — the previous session crashed without `/stop`; no live runner.

Distinguish them via the 6-condition zombie gate.
# Rationale (WHY inline instead of calling helper + WHY each condition): core/config/rationale/start-recovery-ceremony.md
**SSOT: `core/scripts/runner-dead-check.sh` — conditions MUST stay in sync.**

**Every probe call MUST use the explicit `MIND_AGENT=<agent-name>` prefix.**

Probe condition 2 (heartbeat):

Bash: `MIND_AGENT=<agent-name> bash core/scripts/heartbeat-stale.sh`

**IF output is `fresh`** → live reducer runner detected (scenario 1). This second
terminal activates as a **Worker Body** (asp-306 / g-306-73 one-mind-two-bodies):
do NOT stop here, do NOT print a refusal, and DO NOT auto-recover the reducer —
that would clobber the active loop. Proceed to the **Worker Body Activation
Sequence** below. The two commands next are alternatives a HUMAN may type
instead; neither is this session's next step.

**To take over the reducer role instead** (reducer genuinely wedged despite fresh
heartbeat): `/start <agent-name> --recover --force`

**To open a read-only/assistant observer window**: `/start <agent-name> --mode reader`
or `/start <agent-name> --mode assistant`

**Worker Body Activation Sequence:**

W-pre. **Ex-Worker Same-Terminal Guard** (g-306-210 — the RUNNING-branch half of
    Step 0-pre2 below, which sits in the IDLE branch and so never reached this path).

    **This step must run BEFORE W0** — not at W1 as first proposed. A refusal is
    only side-effect-free when it fires before the destructive write (guard-1813).

    Bash: `test -f "agents/<agent-name>/sessions/$MIND_SID/working-memory.yaml" && echo "EX_WORKER_FORK_PRESENT" || echo "no-fork"`

    IF output is `EX_WORKER_FORK_PRESENT`: run 0-pre2's daemon hoist FIRST —
    `bash core/scripts/mind-api-start.sh || echo "[start-worker] daemon-start
    failed (non-fatal)" >&2` — then STOP. Do NOT proceed to W0. Display the
    same fresh-terminal message as 0-pre2. (Reuses that MESSAGE, not its STEPS,
    so the hoist repeats here — guard-3448, g-115-9671.)


    IF output is `no-fork`: continue to W0.

W0. **Bind this session** (worker variant — MUST NOT touch `running-session-id` or
    `latest-session-id`; those are reducer-owned):

    Bash: `if [ -z "$MIND_SID" ]; then echo "ERROR:EMPTY_MIND_SID"; exit 1; fi; bash core/scripts/sid-collision-check.sh "<agent-name>" "$MIND_SID" || { echo "ERROR:SID_COLLISION"; exit 2; }; bash core/scripts/session-binding-write.sh --sid "$MIND_SID" --agent "<agent-name>" --mode autonomous --retire-legacy >/dev/null && echo "BOUND_WORKER:$MIND_SID"`

    **HALT ON EMPTY MIND_SID** — display the same error as IDLE Step 0 below.
    **HALT ON SID_COLLISION** — display the same error as IDLE Step 0 below.

W0.4. **Write Body manifest** `--role worker` (FORK-BODY Phase 1B — g-306-62):

    Bash: `bash core/scripts/body-manifest.sh write --sid "$MIND_SID" --agent "<agent-name>" --role worker >/dev/null || echo "[start-worker] body-manifest write failed (non-fatal)" >&2`


W1. **Fork canonical WM** (FORK-BODY Phase 1B — private WM snapshot for the worker):

    Bash: `mkdir -p "agents/<agent-name>/sessions/$MIND_SID" && cp "agents/<agent-name>/session/working-memory.yaml" "agents/<agent-name>/sessions/$MIND_SID/working-memory.yaml" 2>/dev/null && echo "WM_FORKED" || echo "[start-worker] WM fork failed — worker starts with empty WM (degraded but operational)" >&2`


W0.5. **Open session telemetry** (session-telemetry WP1 — fire-and-forget):

    Bash: `TSID="$MIND_SID" TAGENT="<agent-name>" TMODE="worker" py -3 -c 'import os,sys; sys.path.insert(0,"core/scripts"); from _session_telemetry import write_open; write_open(sid=os.environ["TSID"], agent=os.environ["TAGENT"], mode=os.environ["TMODE"], started_by="claude-code")' >/dev/null 2>&1 || true`

W2. **Ensure daemon** (fail-open):

    Bash: `bash core/scripts/mind-api-start.sh || echo "[start-worker] daemon-start failed (non-fatal)" >&2`

W3. **Invoke worker loop**:

    Skill(worker-loop) with args: `<agent-name>`

    (Worker runs select→claim→execute only. Encode/reflect/state-update are the
    Reducer's sole responsibility at aspirations-consolidate generalize-down.
    State stays RUNNING under the Reducer's SID — this worker does NOT set
    agent-state, agent-mode, or persona-active.)

**IF output is `absent`** → INERT (g-357-51; rationale: start-recovery-ceremony.md).
Do NOT walk the inline conditions below — ask the canonical gate, which admits
absence only beside a positive death signal and vetoes on life evidence:

Bash: `MIND_AGENT=<agent-name> bash core/scripts/runner-dead-check.sh; echo "rdc_rc=$?"`

**IF rdc_rc == 0** → **AUTO-RECOVER** (block below); else → live runner: print
the helper's stderr + the heartbeat=fresh message, then proceed to the
**Worker Body Activation Sequence**. No state changes.

**IF output is `stale`** → probe condition 2.5:

Bash: `MIND_AGENT=<agent-name> bash core/scripts/runner-recent-block.sh <agent-name>; echo "recent_block_rc=$?"`


**IF recent_block_rc != 1** → runner appears alive (rc=0) OR probe errored
(rc=2+). Either way DO NOT auto-recover. Output the same "live runner detected"
message as the heartbeat=fresh path. DONE. No state changes.

**IF recent_block_rc == 1** → no recent BLOCK; continue to conditions 3 and 4:

Bash: `MIND_AGENT=<agent-name> bash core/scripts/session-signal-exists.sh stop-requested; echo "stop_req_rc=$?"`
Bash: `MIND_AGENT=<agent-name> bash core/scripts/background-jobs.sh has-pending; echo "bg_jobs_rc=$?"`


**IF stop_req_rc == 1 AND bg_jobs_rc == 1** (no stop-requested + no registered
background jobs; recent_block_rc == 1 already verified above) → run the
canonical gate ONCE more before touching state (g-357-51: its pre-kill re-check
vetoes on life evidence — a provider rate-limit backoff makes every inline
condition above true on a LIVE loop):

Bash: `MIND_AGENT=<agent-name> bash core/scripts/runner-dead-check.sh; echo "rdc_rc=$?"`

**IF rdc_rc != 0** → DO NOT auto-recover: print its `[5]` line + the "live
runner detected" message, then the **Worker Body Activation Sequence**.

**IF rdc_rc == 0** → **AUTO-RECOVER**
(zombie confirmed, scenario 2). Same cleanup as Step 0.7's explicit `--recover`
branch and as recovery-gate.sh's `_perform_recovery`.
# Rationale (WHY state-set-first ordering): core/config/rationale/start-recovery-ceremony.md

  Bash: `MIND_AGENT=<agent-name> bash core/scripts/session-state-set.sh IDLE`

  If `session-state-set.sh` exits non-zero, fail loud — do NOT fall through
  to manifest-clear. A failed state-set leaves state=RUNNING + sid present
  (normal RUNNING, recoverable on next SessionStart). Output:
  "ERROR: Failed to set agent-state to IDLE (session-state-set.sh non-zero exit).
   Manifest-clear was SKIPPED to avoid half-recovered zombie. Investigate
   agents/<agent-name>/session/agent-state directly before retrying." DONE.

  **Session-telemetry crash close (WP5)** — BEFORE manifest-clear deletes `running-session-id`.
  # Rationale (WHY crash-close before manifest-clear): core/config/rationale/start-recovery-ceremony.md
  Bash: `RECSID=$(cat "agents/<agent-name>/session/running-session-id" 2>/dev/null | tr -d '\r\n'); [ -n "$RECSID" ] && TSID="$RECSID" TAGENT="<agent-name>" py -3 -c 'import os,sys; sys.path.insert(0,"core/scripts"); from _session_telemetry import write_crash; write_crash(sid=os.environ["TSID"], agent=os.environ["TAGENT"])' >/dev/null 2>&1 || true`

  Bash: `MIND_AGENT=<agent-name> bash core/scripts/runner-claim.sh release --agent <agent-name> || true`
  DDB claim release with the crashed session's OLD on-disk runner-token —
  same rationale, guarantees and ordering as Step 0.7: MUST run BEFORE
  manifest-clear (`runner-token` is `recovery_action: clear`). Fail-open.

  Bash: `MIND_AGENT=<agent-name> bash core/scripts/session-manifest-clear.sh`
  Runs AFTER state-set IDLE succeeded (mirrors aspirations-graceful-stop D1→D6).

# Rationale: core/config/rationale/start-observer-and-worker-activation.md — On success, output

  **Fall through to Step 1** — state is now IDLE, which routes to the IDLE
  branch below.

**ELSE** (recent BLOCK in last 5 min OR stop-requested set OR background-jobs
pending OR script error) → safety hold-back. Auto-recovery would clobber a
live runner or in-flight work; route the user to the right resolution:

```
⚠ Agent '<agent-name>' is in autonomous mode (RUNNING state), heartbeat stale,
  but auto-recovery was held back to preserve in-flight work:
    - <include if recent_block_rc == 0: "a stop-hook BLOCK was logged in the last 5 minutes — runner appears alive despite stale heartbeat (transient platform-hook timeout suspected). If you believe the runner is genuinely wedged, force recovery with --recover --force">
    - <include if stop_req_rc == 0: "a graceful stop is in flight (stop-requested signal present) — re-run /stop <agent-name> to finalize the stop">
    - <include if bg_jobs_rc == 0: "registered Tier-A background-jobs are still tracked (see agents/<agent-name>/session/background-jobs.yaml) — collect or kill them before recovering">
    - <include if bg_jobs_rc not in (0,1): "background-jobs.sh has-pending probe returned an unexpected exit (rc=<bg_jobs_rc>) — investigate the script before forcing recovery">

To force recovery anyway (CLOBBERS in-flight work — only when you know
the in-flight signal is itself stale):
  /start <agent-name> --recover --force

Or open a read-only/assistant window alongside the (maybe-) running loop:
  /start <agent-name> --mode reader
  /start <agent-name> --mode assistant
```

DONE.

#### RUNNING + requested mode is `reader` or `assistant` (Observer Session)

# Rationale: core/config/rationale/start-observer-and-worker-activation.md — The observer session coexists with the autonomous

0-pre. **Ex-Worker Same-Terminal Guard** (g-306-210 — the observer half of Step
   0-pre2 below, which sits in the IDLE branch and so never reached a reader/
   assistant bind taken while the agent is RUNNING).

   "Observers never fork a WM" is true of what an observer WRITES and says
   nothing about what it INHERITS. `bash-agent-inject.py` keys `BODY_ROLE=worker`
   + `BODY_WM_PATH` on the fork file's EXISTENCE unless a reader/assistant
   binding marks the session LANDED (`landed_mode_in`), which only its worker
   `/stop` may claim (it closes the Body). Step 0.4 then writes
   `--role observer`, which RESETS that manifest to
   `role: observer` / `body_state: active` / `forked_wm_hash: null` — so the
   cleanup sweep's preserve path later stages a fork with no hash sidecar, and
   `body-merge` takes its documented degraded branch (no hash → the
   never-diverged short-circuit is skipped, so an orphan merges as if divergent)
   with observer scribble mixed in. Read-only in intent, corrupting in effect.

   Bash: `test -f "agents/<agent-name>/sessions/$MIND_SID/working-memory.yaml" && echo "EX_WORKER_FORK_PRESENT" || echo "no-fork"`

   IF output is `EX_WORKER_FORK_PRESENT`: run 0-pre2's daemon-start hoist
   FIRST — `bash core/scripts/mind-api-start.sh || echo "[start] daemon-start
   failed (non-fatal)" >&2` — then STOP. Do NOT proceed to Step 0. Display
   the same fresh-terminal message as 0-pre2. (Reuses 0-pre2's MESSAGE, not its
   STEPS, so the hoist is repeated here — guard-3448, g-115-9671.)
   Placement before Step 0 is
   load-bearing for the same reason as W-pre (guard-1813): the manifest reset at
   Step 0.4 is the destructive write, so a refusal after it protects nothing.

   IF output is `no-fork`: continue to Step 0.

0. **Bind session** (observer variant — MUST NOT touch `agents/<agent-name>/session/latest-session-id`):

   Bash: `if [ -z "$MIND_SID" ]; then echo "ERROR:EMPTY_MIND_SID"; exit 1; fi; bash core/scripts/sid-collision-check.sh "<agent-name>" "$MIND_SID" || { echo "ERROR:SID_COLLISION"; exit 2; }; bash core/scripts/session-binding-write.sh --sid "$MIND_SID" --agent "<agent-name>" --mode "<target-mode>" --retire-legacy >/dev/null && echo "BOUND:$MIND_SID" && printf '\n╔════════════════════════════════════════════════════════════╗\n║                                                            ║\n║    ✓  RACE_WINDOW_CLOSED                                   ║\n║       Safe to /start another agent in another terminal     ║\n║                                                            ║\n╚════════════════════════════════════════════════════════════╝\n\n'`

   `$MIND_SID` is injected by the PreToolUse hook (`core/scripts/bash-agent-inject.py`) — the single source of truth for this session's SID.

   `<target-mode>` here is the observer mode from the `--mode` flag on `/start` (`reader` or `assistant`). Substituted by the LLM at invocation time.

   Phase 2.6: the binding lives at `agents/<agent-name>/sessions/$MIND_SID/binding.yaml` — full intel (agent, mode, started_at, started_by), no root-cruft `.active-agent-<SID>` file. The `--retire-legacy` flag deletes any pre-Phase-2.6 `.active-agent-<SID>` file at PROJECT_ROOT to harden against the migration window.

   The collision check is identical to IDLE Step 0 — observer sessions can ALSO stomp a live binding when Claude Code reuses a SID (e.g., a stray `claude --continue` in a new terminal followed by `/start <other> --mode reader`). Refusing the bind at this boundary protects the runner whose binding would otherwise be flipped.

   **DO NOT ADD** a write to `agents/<agent-name>/session/latest-session-id` here. That file is runner-owned (written atomically with `running-session-id` by autonomous Step 3 / Phase C9.9 runner claim and by `session-save-id.sh` four-witness compact match). An observer writing its own SID there desyncs the pair and breaks `/stop`'s runner/observer detection. Observer writes the per-session binding only.

   **HALT ON EMPTY MIND_SID** — if output contains `ERROR:EMPTY_MIND_SID`, STOP and display the same error message shown in IDLE Step 0 below.

   **HALT ON SID_COLLISION** — if output contains `ERROR:SID_COLLISION`, STOP and display the same SID_COLLISION message shown in IDLE Step 0 below.

   The PreToolUse[Bash] hook will auto-inject `MIND_AGENT=<agent-name>` on subsequent Bash calls. Write `MIND_AGENT=<other> <cmd>` explicitly if you need a cross-agent probe.

0.4. **Write Body manifest** (FORK-BODY, Phase 1B — g-306-62): record this
   observer session as a Body of the Mind. Observers are read-only and NEVER
   fork the WM (`--role observer` → `forked_wm_hash: null`, no body-WM-file),
   so Phase 1A routing stays agent-wide — this is purely a manifest record that
   a Body exists. On close it will be marked `closed-pending-merge` by stop-hook
   (wired in Phase 1C — g-306-63, where the body-merge consumer lands); in Phase
   1B nothing consumes `body_state`, so a lingering `active` observer manifest is
   fully INERT for routing. Fail-open — a manifest write must never block the bind.
   Bash: `bash core/scripts/body-manifest.sh write --sid "$MIND_SID" --agent "<agent-name>" --role observer >/dev/null || echo "[start] body-manifest write failed (non-fatal, Phase 1B inert)" >&2`

0.5. **Open session telemetry** (session-telemetry WP1, 2026-06-03): write the
# Rationale: core/config/rationale/start-observer-and-worker-activation.md — initial status=active record so this observer sess
   Bash: `TSID="$MIND_SID" TAGENT="<agent-name>" TMODE="<target-mode>" py -3 -c 'import os,sys; sys.path.insert(0,"core/scripts"); from _session_telemetry import write_open; write_open(sid=os.environ["TSID"], agent=os.environ["TAGENT"], mode=os.environ["TMODE"], started_by="claude-code")' >/dev/null 2>&1 || true`

1. **Ensure daemon is running** (fail-open):
   - Bash: `bash core/scripts/mind-api-start.sh || echo "[start] daemon-start failed (non-fatal)" >&2`

2. **Skip all state-writing scripts** — do NOT call:
   - `session-mode-set.sh` (would overwrite autonomous mode)
   - `session-state-set.sh` (state stays RUNNING for the runner)
   - `session-persona-set.sh` (would interfere with runner)
   - `owncloud-pull.sh` (the IDLE branch's Step 2.6 continuity pull is
     INTENTIONALLY omitted here): an observer coexists with a live autonomous
     runner that is actively writing continuity files (handoff.yaml,
     working-memory.yaml, ...). A pull would download S3 over those files and
     race the runner's in-flight writes — the same reason observers skip every
     other state write. The observer reads whatever local state exists. If an
     observer on a freshly-moved machine sees stale data, the correct path is
     `/stop` (which routes through IDLE and runs Step 2.6) — or, for a crashed
     runner, the zombie auto-recovery flips to IDLE and Step 2.6 fires there.

3. **Mode-specific setup:**

   **Reader observer:**
   - Invoke `/prime` (with `--read-only` context — reader mode)
   - Load mode instructions: Read `core/config/modes/reader.md`
   - Output: "Reader mode active (observer). The autonomous loop continues in its session. I have read-only access to all accumulated knowledge. Ask me anything."

   **Assistant observer:**
   - Invoke `/prime`
   - Load mode instructions: Read `core/config/modes/assistant.md`
   - Output: "Assistant mode active (observer). The autonomous loop continues in its session. I can learn when you teach me — give me directives like 'learn about X' or 'remember that Y'.\n\n⚠ Note: Concurrent writes to working memory or the knowledge tree may conflict with the running loop. Reader mode is safer for observation only."

### IDLE (agent-state contains "IDLE")

0-pre. **Interrupted-stop check (FW-11, g-317-09 / g-317-14)**

   Before any binding or resume work, detect an autocompact-interrupted graceful
   stop, so the IDLE→RUNNING flip below cannot strand its consolidation/handoff
   (the explicit-`/start` twin of the CLAUDE.md Session Start Protocol check).

   Bash: `MIND_AGENT=<agent-name> bash core/scripts/stop-checkpoint.sh resume-needed`

   # Rationale (WHY the MIND_AGENT= prefix and the mode test): core/config/rationale/start-runner-claim-and-body-fork.md

   - **Exit 0** (a `stop-checkpoint.json` is present — a prior `/stop` was
     interrupted mid-sequence):
     - Read the current on-disk mode: Bash:
       `MIND_AGENT=<agent-name> bash core/scripts/session-mode-get.sh`
     - **If current mode == `autonomous`** (the stop never reached D7, so its
       consolidation/handoff may be incomplete): invoke
       `/aspirations-graceful-stop --resume`. It idempotently completes the
       remaining stop obligations, clears the checkpoint and ends the turn.
       DONE — do NOT proceed to Step 0. After it completes, display:
       > Detected an autocompact-interrupted graceful stop and completed its
       > consolidation/handoff first so no learning is lost. Re-run
       > `/start <agent-name> [--mode <mode>]` to resume.
     - **Else** (mode is already `assistant`/`reader` — D7 ran, so D4 consolidate
       landed and only D7's own checkpoint-clear was missed): Bash:
       `MIND_AGENT=<agent-name> bash core/scripts/stop-checkpoint.sh clear`
       to retire the stale sentinel, then continue to Step 0 normally.
   - **Exit 1** (the common case — no interrupted stop, or the resume-count
     breaker tripped) **or 2** (error — say so, fail open): continue to Step 0.

0-pre2. **Ex-Worker Same-Terminal Guard (msg-20260804-220643-alpha-5346)**

   A session whose SID previously ran as a WORKER Body cannot cleanly bind
   here in ANY mode — and must NEVER become the reducer. The per-SID fork
   file `agents/<agent-name>/sessions/$MIND_SID/working-memory.yaml`
   survives wind-down BY DESIGN (generalize-down gates re-merge on manifest
   `body_state`, not file absence; the only unlink in body-merge is the
   staged-copy set, a different file family), and `bash-agent-inject.py`
   exports `BODY_ROLE=worker` + `BODY_WM_PATH` on that file's EXISTENCE for
   EVERY Bash call in this session — the hook itself documents the hazard at
   its export site. Proceeding to the IDLE→RUNNING flip would produce a
   MISLABELED REDUCER that reports success: state flips RUNNING, the DDB
   claim is acquired, "Agent resumed" prints — but reducer-only writes stay
   suppressed and reducer WM writes land in the fork (measured live
   2026-08-04, alpha on desktop-host, SID 301a45f2: `BODY_ROLE=worker`
   verified in the live environment of the wound-down session). Reader/
   assistant binds would claim a landing (0-pre), so the refusal is mode-wide.
   **Mode-wide is a claim about SCOPE, not about this step's reach** — THIS
   step guards only the IDLE branch. The two other binding paths carry their
   own copy of the probe, placed ahead of their own first destructive write:
   RUNNING-worker at `W-pre` and RUNNING-observer at `0-pre` (both g-306-210).
   The UNINITIALIZED branch is deliberately UNGUARDED, and that covers BOTH of
   its fork-capable paths — Phase A-0 transplant-resume and the cross-box worker
   (which forks unconditionally: `write_manifest` sets `fork_needed = True`
   whenever `reducer_sid == "remote"`). Neither can meet a pre-existing fork on
   a FIRST bind, because reaching one requires a clone carrying a
   `sessions/<SID>/working-memory.yaml` whose SID collides with a fresh
   session's on the destination box, and SIDs are per-machine per-session. Every
   SUBSEQUENT bind on a cross-box worker box lands in the IDLE branch — the box
   stays IDLE by design and never writes `running-session-id` — so THIS step is
   what guards the re-activation case there. Stated rather than built; if a
   transplant is ever observed carrying live session dirs, this is the
   assumption to revisit first.
   The refusal is deliberate — there is NO safe in-place cleanup: deleting
   the fork from inside the mislabeled session is a reducer-only operation
   performed by a non-reducer, with unmerged divergence as the stake.

   Bash: `test -f "agents/<agent-name>/sessions/$MIND_SID/working-memory.yaml" && echo "EX_WORKER_FORK_PRESENT" || echo "no-fork"`

   IF output is `EX_WORKER_FORK_PRESENT`: ACT on the half this guard does not
   own, THEN STOP. Do NOT proceed to Step 0. The guard refuses the PROMOTION,
   not the PROCESS — the daemon is box-level and cannot promote a fork.
   Fail-open; never let it block the refusal. Why + incident:
   `core/config/rationale/start-daemon-hoist.md` (g-115-9671).

   Bash: `bash core/scripts/mind-api-start.sh || echo "[start] daemon-start failed (non-fatal)" >&2`

   Display, naming which half was handled:
   > ⚠ This terminal's session (SID `$MIND_SID`) previously ran as a WORKER
   > Body for `<agent-name>`. Its fork file still exists, so this session can
   > never become the reducer or bind here in any mode. `/stop <agent-name>`
   > lands it in assistant mode (reader with `--reader`) and closes the Body
   > if open.
   >
   > Or open a NEW terminal and run `/start <agent-name>` there — a fresh SID
   > has no fork file. Any unmerged divergence from the worker run is safe:
   > its `body-manifest.yaml` records the state, and a
   > `closed-pending-merge` body is merged automatically at the next
   > reducer consolidation.
   DONE.

   IF output is `no-fork`: continue to Step 0.

0. **Rebind Agent to Session**

   Bash: `if [ -z "$MIND_SID" ]; then echo "ERROR:EMPTY_MIND_SID"; exit 1; fi; bash core/scripts/sid-collision-check.sh "<agent-name>" "$MIND_SID" || { echo "ERROR:SID_COLLISION"; exit 2; }; bash core/scripts/session-binding-write.sh --sid "$MIND_SID" --agent "<agent-name>" --mode "<target-mode>" --retire-legacy >/dev/null && echo "BOUND:$MIND_SID" && printf '\n╔════════════════════════════════════════════════════════════╗\n║                                                            ║\n║    ✓  RACE_WINDOW_CLOSED                                   ║\n║       Safe to /start another agent in another terminal     ║\n║                                                            ║\n╚════════════════════════════════════════════════════════════╝\n\n'`

   `$MIND_SID` is the authoritative this-session SID, injected by the PreToolUse[Bash] hook (`core/scripts/bash-agent-inject.py`). See `guard-341`.

   `<target-mode>` substitution: the LLM substitutes the determined target mode (from the `--mode` flag, or `autonomous` by default) when emitting this Bash call. Mode determination happens implicitly at /start parse time — by the time the LLM reads this line, the target mode is known.

   Phase 2.6: the binding lives at `agents/<agent-name>/sessions/$MIND_SID/binding.yaml` — full intel (agent, mode, started_at, started_by). The dir name IS the SID. Multiple sessions for one agent appear as multiple sibling dirs under `agents/<agent-name>/sessions/`. The `--retire-legacy` flag deletes any pre-Phase-2.6 `.active-agent-<SID>` file at PROJECT_ROOT.

   The trailing `RACE_WINDOW_CLOSED` line is the explicit "safe to /start the next agent" signal — once the binding is committed, no concurrent `/start` in another terminal can interfere with THIS agent's identity. The remaining work (`/prime`, mode setup, `/boot`, aspirations loop) only touches per-agent files (different agent dir) and properly-locked shared files (`world/team-state.yaml` via `locked_modify_yaml`, `world/board/*.jsonl` via `locked_append_jsonl`, `world/aspirations.jsonl` via `locked_modify_jsonl`). Users who want to start multiple agents in parallel: when you see `RACE_WINDOW_CLOSED`, open the next terminal and `/start <other>` immediately — no wait needed.

   `sid-collision-check.sh` refuses the bind when the binding for `$MIND_SID` already binds to a DIFFERENT agent whose runner is alive (`agent-state=RUNNING` AND heartbeat fresh). It is aware of both Phase 2.6 `agents/*/sessions/<SID>/binding.yaml` and legacy `.active-agent-<SID>` layouts. Closes the `claude --continue`/`--resume` SID-reuse path that silently overwrites a live binding (2026-05-12 zeta-bravo cross-binding incident). DO NOT add a `--force` override — the platform offers `claude --fork-session` for the user's explicit "I want a separate session" intent.

   **DO NOT ADD** a write to `agents/<agent-name>/session/latest-session-id` here. That file is runner-owned: for reader/assistant modes it must not be written by non-runner sessions (same rule as observer Step 0 above); for autonomous mode, Step 3 below performs the atomic pair-write of `latest-session-id` + `running-session-id` together — that is the single canonical runner-claim site.

   **HALT ON EMPTY SID** — if output contains `ERROR:EMPTY_MIND_SID`, STOP. Do NOT proceed to Step 1. Display to the user:
   > Cannot bind this terminal to agent `<agent-name>`: the PreToolUse[Bash] hook did not inject `MIND_SID`. This usually means the hook timed out or failed silently. Check the hook wiring in `.claude/settings.json` and `core/config/hook-registry.json`, then close this terminal, open a new one, and retry `/start <agent-name>`.

   **HALT ON SID_COLLISION** — if output contains `ERROR:SID_COLLISION`, STOP. Do NOT proceed to Step 1. Display to the user (substituting the bound agent name from the stderr `bound_to=` field):
   > Cannot bind this terminal to agent `<agent-name>`: session_id `$MIND_SID` is already bound to a DIFFERENT agent (whose runner is currently RUNNING with a fresh heartbeat).
   >
   > This terminal likely ran `claude --continue` or `claude --resume` and inherited a live session's id. Two windows sharing one session_id will corrupt both agents' bindings and silently kill the autonomous loop.
   >
   > **Fix**: close this terminal AND relaunch Claude Code with `claude --fork-session` (which forces a new session_id). Or `/stop` the other agent first.

   The PreToolUse[Bash] hook will auto-inject `MIND_AGENT=<agent-name>` on subsequent Bash calls from the binding file. Write `MIND_AGENT=<other> <cmd>` explicitly if you need a deliberate cross-agent probe (the hook detects and preserves explicit overrides).

0.4. **Write Body manifest** (FORK-BODY, Phase 1B — g-306-62) — reader/assistant
   modes ONLY here. These observer-class sessions are recorded now with
   `--role observer` (never forks; INERT for routing). For **autonomous** mode
   the Body manifest is written LATER with `--role worker`, AFTER the
   running-session-id claim (Step 3 below) — so the reducer-aware fork decision
   reads the freshly-claimed running-session-id. Writing it here for autonomous
   would read a stale/empty running-session-id and could wrongly fork the
   reducer, so autonomous is intentionally skipped at this site. Fail-open.
   - IF target-mode is `reader` or `assistant`:
     Bash: `bash core/scripts/body-manifest.sh write --sid "$MIND_SID" --agent "<agent-name>" --role observer >/dev/null || echo "[start] body-manifest write failed (non-fatal, Phase 1B inert)" >&2`
   - IF target-mode is `autonomous`: skip — the worker FORK-BODY step after the
     runner claim (Step 3) writes it.

0.5. **Open session telemetry** (session-telemetry WP1, 2026-06-03): write the
# Rationale: core/config/rationale/start-runner-claim-and-body-fork.md — initial status=active record for THIS session so i
   Bash: `TSID="$MIND_SID" TAGENT="<agent-name>" TMODE="<target-mode>" py -3 -c 'import os,sys; sys.path.insert(0,"core/scripts"); from _session_telemetry import write_open; write_open(sid=os.environ["TSID"], agent=os.environ["TAGENT"], mode=os.environ["TMODE"], started_by="claude-code")' >/dev/null 2>&1 || true`


2. Set mode: Bash: `MIND_AGENT=<agent-name> bash core/scripts/session-mode-set.sh <target-mode>`

   **HALT ON NON-ZERO EXIT (g-115-1032, 2026-05-21)** — if `session-mode-set.sh`
   exits non-zero, STOP. Do NOT proceed to step 2.5 / mode-specific branches.
   Mode signal write failed; disk default (absence of `agent-mode`) is reader
   per CLAUDE.md "Mode System". Without this halt, an assistant-mode `/start`
   that silently failed the mode-set would land the agent in reader mode (the
   disk default), and the mode-specific branch below would emit a misleading
   "Assistant mode active" output while the agent's persona/loop/write
   capabilities silently mismatch the user's stated intent. Display:
   > Cannot transition agent `<agent-name>` to mode `<target-mode>`
   > (session-mode-set.sh exited non-zero). Investigate stderr above and
   > retry `/start <agent-name> --mode <target-mode>`.


2.5. Clear stale stop signals (runs for ALL modes — this is the single cleanup
   site for stop-requested / stop-loop on IDLE entry):
   Bash: `MIND_AGENT=<agent-name> bash core/scripts/session-signal-clear.sh stop-requested`
   Bash: `MIND_AGENT=<agent-name> bash core/scripts/session-signal-clear.sh stop-loop`

   Hoisted here so a partial /stop that left `stop-requested` on disk (e.g., the
   session was closed after graceful-stop D1 ran but before D3 cleared it)
   doesn't survive into reader or assistant mode. Clear is REFUSED (rc=1) on a live
   stop: core/config/rationale/vessel-stop-clear-guard.md. Do NOT also
   do this clear in the autonomous sub-path below — it's already done HERE.
   Do NOT add this clear to the RUNNING observer branch above — observers MUST
   NOT touch signal files (that's the observer contract).

2.6. Pull continuity files from S3 (own-cloud machine-move resume — runs for ALL modes):
   Bash: `MIND_AGENT=<agent-name> bash core/scripts/owncloud-pull.sh --agent "<agent-name>" || echo "[owncloud-pull] WARN: continuity pull returned non-zero — resuming from local state (may be stale on a just-moved machine; the periodic sweep reconciles next tick)"`




3. Based on target mode:

   **Reader mode:**
   - Bash: `bash core/scripts/mind-api-start.sh || echo "[start] daemon-start failed (non-fatal)" >&2`
     (Ensure runtime daemon is up. Fail-open — same rationale as autonomous mode above.)
   - Set persona: Bash: `MIND_AGENT=<agent-name> bash core/scripts/session-persona-set.sh true`
   - Seed session_start: Bash: `date +%Y-%m-%dT%H:%M:%S | MIND_AGENT=<agent-name> bash core/scripts/wm-set.sh session_start`
     (Populates the WM top-level `session_start` key declared in wm.py:41.
     Consumed by `session-artifacts-count.sh` to bound "created-since-session-start"
     counts for the productivity-stop-gate encoding_ratio; the helper exits 2
     on unset, which makes the gate treat total artifacts as 0. Seeded here on
     every /start entry; preserved across autocompact via
     `wm.py::SESSION_IDENTITY_FIELDS`; cleared by /stop's
     `wm-clear-identity.sh` (graceful-stop D4.5).)
   - Invoke `/prime` (with `--read-only` context — reader mode)
   - Load mode instructions: Read `core/config/modes/reader.md`
   - Output: "Reader mode active. I have access to all accumulated knowledge. Ask me anything."

   **Assistant mode:**
   - Bash: `bash core/scripts/mind-api-start.sh || echo "[start] daemon-start failed (non-fatal)" >&2`
     (Ensure runtime daemon is up. Fail-open — same rationale as autonomous mode above.)
   - Set persona: Bash: `MIND_AGENT=<agent-name> bash core/scripts/session-persona-set.sh true`
   - Seed session_start: Bash: `date +%Y-%m-%dT%H:%M:%S | MIND_AGENT=<agent-name> bash core/scripts/wm-set.sh session_start`
     (Same rationale as reader mode above — populates the WM top-level
     `session_start` key consumed by `session-artifacts-count.sh`.)
   - Invoke `/prime`
   - Load mode instructions: Read `core/config/modes/assistant.md`
   - Output: "Assistant mode active. I can learn when you teach me — give me directives like 'learn about X' or 'remember that Y'."

   **Autonomous mode:**
   (stop-requested / stop-loop already cleared in Step 2.5 above — don't repeat.)
   - Bash: `bash core/scripts/mind-api-start.sh || echo "[start] daemon-start failed (non-fatal — wrapper auto-spawn is fallback)" >&2`
# Rationale: core/config/rationale/start-runner-claim-and-body-fork.md — (Ensure runtime daemon is up before any wrapper ca
   - Bash: `MIND_AGENT=<agent-name> bash core/scripts/output-style-gate.sh --mode autonomous`
     (Layer-B gate for guard-454 / rb-629 — refuses autonomous mode + Explanatory
     output style, the documented loop-killer combo. Wrapper detects `outputStyle`
     from `.claude/settings.local.json` and forwards to
     `world/scripts/output-style-mode-guard.sh`. Fail-open if any precondition
     is missing. Runs BEFORE any state mutation so a refusal leaves agent-state
     untouched. Exit codes: 0=proceed, 2=REFUSE, 3=override accepted.)
     - On exit 2 (REFUSE): STOP /start. Display:
       > Layer-B gate refused autonomous mode + Explanatory output style
       > (guard-454, rb-629 — known silent-loop killer). Either run
       > `/output-style default` and re-issue `/start <agent-name>`, or call
       > the gate directly with `--override "<justification>"` to audit-log
       > and proceed.
     - On exit 3 (override accepted): proceed; the gate logged an audit entry
       to `world/output-style-overrides.jsonl`.
     - On exit 0: proceed normally.
   - (The first `heartbeat-tick.sh` is deliberately DEFERRED to after the DDB
     acquire below — g-328-31.)
     # Rationale (WHY the first heartbeat waits for the acquire): core/config/rationale/start-runner-claim-and-body-fork.md
   - Bash: `if [ -z "$MIND_SID" ]; then echo "ERROR:EMPTY_MIND_SID"; exit 1; fi; RUNNER_TOKEN=$(py -3 -c "import uuid;print(uuid.uuid4())" 2>/dev/null || python3 -c "import uuid;print(uuid.uuid4())" 2>/dev/null); [ -n "$RUNNER_TOKEN" ] || { echo "ERROR:RUNNER_TOKEN_GEN_FAILED"; exit 3; }; AGENT_STATE_DIR="agents/<agent-name>/session"; mkdir -p "$AGENT_STATE_DIR" && echo "$MIND_SID" > "$AGENT_STATE_DIR/running-session-id.tmp" && mv "$AGENT_STATE_DIR/running-session-id.tmp" "$AGENT_STATE_DIR/running-session-id" && echo "$MIND_SID" > "$AGENT_STATE_DIR/latest-session-id.tmp" && mv "$AGENT_STATE_DIR/latest-session-id.tmp" "$AGENT_STATE_DIR/latest-session-id" && echo "$RUNNER_TOKEN" > "$AGENT_STATE_DIR/runner-token.tmp" && mv "$AGENT_STATE_DIR/runner-token.tmp" "$AGENT_STATE_DIR/runner-token" && echo "RUNNER_TOKEN=$RUNNER_TOKEN"`
     (Canonical runner-claim: writes THREE files atomically — `running-session-id`, `latest-session-id`, and a framework-owned `runner-token` UUID4 — into `agents/<agent-name>/session/`; the `agents/` prefix MUST stay in the path. DO NOT split these writes into separate Bash commands — the triple-write is the atomic unit. DO NOT remove the `RUNNER_TOKEN_GEN_FAILED` halt. Per rb-323/guard-403 it MUST precede the state-set RUNNING below.)
     # Rationale (WHY three files, the token and the ordering): core/config/rationale/start-runner-claim-and-body-fork.md

     **HALT ON RUNNER_TOKEN_GEN_FAILED** — if output contains `ERROR:RUNNER_TOKEN_GEN_FAILED`, STOP. Both `py -3` and `python3` failed to generate a UUID. Display to the user:
     > Cannot start agent `<agent-name>`: the framework-owned runner-token could not be generated (Python unavailable). Check that `py -3` or `python3` works; the runner-token is required for SID-collision detection.

# Rationale: core/config/rationale/start-runner-claim-and-body-fork.md — - DDB runner-claim acquire (single-runner lifecycl
     Bash: `MIND_AGENT=<agent-name> bash core/scripts/runner-claim.sh acquire --agent <agent-name>; RC=$?; echo "ACQUIRE_RC=$RC"; bash core/scripts/runner-claim-acquire-verdict.sh "$RC"` (add ` --reducer-only` if Step 0.5 set `reducer_only`)

     **Act on the verdict word, not the integer:**
     - **`proceed`** (acquired, or a daemon error: fail-open) → skip CW-pre..CW3; continue at `current_focus` below.
     - **`halt`** (rc=2: the acquire never reached the backend) → do what its stderr line says; never write RUNNING.
     - **`join-as-worker`** (live reducer elsewhere) → run CW-pre..CW3: this box joins as a SECOND BODY. It is NOT a refusal; do not stop to offer options.
     - **`refuse`** (only with `--reducer-only`) → HALT; get the holder from `runner-claim.sh status --agent <agent-name>` and display:

     > Cannot start `<agent-name>` in autonomous mode — another machine holds a live
     > runner claim (DDB session-lock).
     > Holder: <machine_id>, heartbeat <age>s old (threshold <stale_after>s).
     > `--recover --force` will NOT help from this box: `agent-state` is
     > machine-local, so it reads IDLE here and recovery finds nothing to recover.
     > The three real options:
     >   /start <agent-name> — a bare re-issue auto-joins as a SECOND body from this
     >   box (it executes goals; the reducer keeps encode/reflect/consolidate)
     >   /stop <agent-name> on <machine_id> — then re-issue /start here to move the
     >   reducer to this box
     >   wait out OWNERSHIP_STALE_SECONDS (~65 min) and re-issue /start, which then
     >   reclaims the stale claim via the acquire's §5 stale-lock-break.

     **CW-pre — delete ALL THREE reducer-shaped files FIRST, before anything else.**
     Bash: `AGENT_STATE_DIR="agents/<agent-name>/session"; rm -f "$AGENT_STATE_DIR/running-session-id" "$AGENT_STATE_DIR/latest-session-id" "$AGENT_STATE_DIR/runner-token"; echo "CW_PRE_CLEARED"`

     **CW0 — announce the join** (rc=4 already proved liveness):
     Bash: `MIND_AGENT=<agent-name> bash core/scripts/runner-claim.sh status --agent <agent-name>`
     Tell the user:

     > Reducer for `<agent-name>` is alive on `<machine_id>` (heartbeat <age>s) —
     > joining as a SECOND BODY from this box. This worker executes goals; the
     > reducer keeps encode/reflect/consolidate. To move the reducer here
     > instead: /stop <agent-name> on <machine_id>, then /start here. To refuse
     > the auto-join next time: /start <agent-name> --reducer-only.

     **CW0.5 — bind the session.** Same as the reducer path's W0:
     Bash: `bash core/scripts/session-binding-write.sh --sid "$MIND_SID" --agent <agent-name> --mode autonomous --retire-legacy`
     Bash: `bash core/scripts/sid-collision-check.sh <agent-name> "$MIND_SID"; echo "SIDCOL_RC=$?"`
     **HALT on an empty `$MIND_SID`, on `SIDCOL_RC=2` (collision — either
     `ERROR:SID_COLLISION` cross-agent or `ERROR:SID_COLLISION_SAME_AGENT`), and on
     `SIDCOL_RC=1` (script/usage error).** Only rc=0 continues.

     **CW0.6 — initialize this box.** A worker never runs `/boot`, whose Phase -2
     init pulls `world/` and `meta/`; without it a fresh box's first SELECT dies
     `meta tier NOT READY`:
     Bash: `bash core/scripts/init-mind.sh <agent-name>; echo "CW06_RC=$?"`
     **HALT on non-zero `CW06_RC`** and show its stderr: this box could not pull its
     tiers from the store, so it cannot select goals.
     # Rationale (WHY CW0.6): core/config/rationale/start-runner-claim-and-body-fork.md

     **CW1a — force-fresh the canonical WM from the shared store.** The fork must
     start from the reducer's LATEST push, not this box's read-through cache:
     Bash: `CW1A_OUT="$(bash core/scripts/owncloud-pull.sh --agent <agent-name> --only working-memory.yaml 2>&1)"; CW1A_FRESH_RC=$?; printf '%s\n' "$CW1A_OUT"; case "$CW1A_OUT" in *" local_ahead=0 "*) ;; *" local_ahead="*) [ "$CW1A_FRESH_RC" -eq 0 ] && CW1A_FRESH_RC=3 ;; esac; echo "CW1A_FRESH_RC=$CW1A_FRESH_RC"`
     Do NOT restore the shell copy this pull replaced, and do NOT override
     `bash-store-write-guard` (g-306-375).
     # Rationale (WHY CW1a pulls, never copies): core/config/rationale/start-runner-claim-and-body-fork.md
     Non-zero `CW1A_FRESH_RC` HALTS, except `3` = `local_ahead>0`: the pull skipped a
     locally-diverged copy and exited 0 unrefreshed, and forking it is g-306-494. On
     `3` run CW1a-adopt (`load-conventions.sh working-memory`): adopt the store only on
     a proven three-way divergence, archive-first, ending on `[match]`; else HALT.
     **g-306-378** tracks the deeper LOCAL-WINS push defect under a cross-box fork.

     **CW1b — write the worker body manifest** (forces the fork):
     Bash: `bash core/scripts/body-manifest.sh write --sid "$MIND_SID" --agent <agent-name> --role worker --reducer-sid remote`

     **CW2 — session telemetry** (fire-and-forget; identical idiom to W0.5 above,
     Bash: `TSID="$MIND_SID" TAGENT="<agent-name>" TMODE="worker" py -3 -c 'import os,sys; sys.path.insert(0,"core/scripts"); from _session_telemetry import write_open; write_open(sid=os.environ["TSID"], agent=os.environ["TAGENT"], mode=os.environ["TMODE"], started_by="claude-code")' >/dev/null 2>&1 || true`
     (`|| true` — telemetry must never abort an activation.)

     **CW3** — `Skill(worker-loop)`. Do NOT set `agent-state` RUNNING, do NOT write
     `running-session-id`/`runner-token`, do NOT touch the runner claim, and do NOT
     run `/boot`. State after CW3: `agent-state` IDLE, no reducer-shaped files here.

   - Bash: `MIND_AGENT=<agent-name> bash core/scripts/team-state-update.sh --field "agent_status.<agent-name>.current_focus" --value "\"\"" || true`
     (Clear the previous session's stale current_focus; `""` is the convention-aligned
     "no completion yet this session". Fail-open with `|| true`; stderr is NOT
     suppressed. ORDERING (g-115-4653): this is the FIRST shared/synced write in the
     sequence and MUST stay below the DDB acquire above.)
     # Rationale (WHY clear it, and WHY below the acquire): core/config/rationale/start-runner-claim-and-body-fork.md
   - Bash: `MIND_AGENT=<agent-name> bash core/scripts/team-state-update.sh --field "agent_status.<agent-name>.session_ended" --value "false" || true`
     (Clear stale session_ended from the previous /stop — g-240-72. Without this,
     a partner reading team-state.yaml sees session_ended=true for a live agent
     and may make wrong concurrency assumptions. /stop sets session_ended=true on
     graceful exit; the field then persists until the next /start. We clear here
     instead of removing the field so the absence-vs-false distinction stays
     unambiguous to partner readers. Same fail-open semantics as current_focus
     above — write failure must not block the RUNNING transition. Same g-115-4653
     ordering constraint: shared/synced, so it MUST stay below the acquire.)

   - **Write Body manifest** (FORK-BODY reducer, Phase 1B — g-306-62 / g-330-03): record this
     autonomous session as the Reducer Body, AFTER the running-session-id claim above
     so the reducer-aware fork decision reads the just-claimed running-session-id.
     This is the CLAIM-REDUCER / FORK-BODY split: the triple-write above is
     CLAIM-REDUCER (the existing single-runner claim — running-session-id ==
     $MIND_SID now), and this is FORK-BODY (always writes the manifest). Because
     this session IS the reducer (`role: reducer`), FORK-BODY does NOT fork the
     WM (`forked_wm_hash: null`, no body-WM-file) — Phase 1A routing stays
     agent-wide, byte-identical to pre-Phase-1B behavior. Only a future 2nd+
     worker (a Body started while a DIFFERENT reducer holds running-session-id)
     forks. `reducer_sid` is null in the manifest (this IS the reducer; workers
     and observers populate it from running-session-id). The manifest `role` is
     consumed Mind-side ONLY — it coordinates which terminal owns encode/reflect
     on the shared tree; no external service reads it. Safe before the state flip
     (per-session file write, touches no
     observer-paired signal — keeps the RUNNING→/boot critical section empty per
     the F4 rationale below). Fail-open — a manifest write must never block the
     RUNNING transition.
     Bash: `bash core/scripts/body-manifest.sh write --sid "$MIND_SID" --agent "<agent-name>" --role reducer >/dev/null || echo "[start] body-manifest write failed (non-fatal, Phase 1B inert)" >&2`

   - Bash: `rm -f agents/<agent-name>/session/iteration-checkpoint.json agents/<agent-name>/session/compact-pending agents/<agent-name>/session/compact-checkpoint.yaml`
# Rationale: core/config/rationale/start-runner-claim-and-body-fork.md — (F4 reorder, 2026-05-20: moved BEFORE the state-se
   - Bash: `MIND_AGENT=<agent-name> bash core/scripts/session-signal-clear.sh loop-active`
     (F4 reorder: same rationale — moved before the state flip.)
   - Seed session_start: Bash: `date +%Y-%m-%dT%H:%M:%S | MIND_AGENT=<agent-name> bash core/scripts/wm-set.sh session_start`
     (F4 reorder: moved before the state flip — wm-set is a pure-Bash write
     of a top-level WM key, safe to run at IDLE. Populates the WM top-level
     `session_start` key declared in wm.py:41. Consumed by
     `session-artifacts-count.sh` to bound artifact counts for the
     productivity-stop-gate encoding_ratio. Seeded HERE on /start IDLE→autonomous;
     /boot does NOT re-seed on autocompact restart because
     `wm.py::SESSION_IDENTITY_FIELDS` makes cmd_reset preserve session_start
     across the consolidate→wm-reset→/boot chain — the value survives the
     autocompact boundary without a re-seed. /stop clears it explicitly
     via `wm-clear-identity.sh` in graceful-stop D4.5 — the ONE authorized
     clear site.)
   - Bash: `MIND_AGENT=<agent-name> bash core/scripts/heartbeat-tick.sh --bypass-state`
     (FIRST heartbeat — runs AFTER the DDB acquire above and BEFORE the RUNNING
     flip below. `--bypass-state` is REQUIRED because state is still IDLE here.
     DO NOT add a separate `team-state-update.sh ... last_active` line; it
     duplicates the write heartbeat-tick just performed.)
     # Rationale (WHY this position, between the acquire and the flip): core/config/rationale/start-runner-claim-and-body-fork.md
   - Bash: `MIND_AGENT=<agent-name> bash core/scripts/session-state-set.sh RUNNING`
     (State flip. MUST be the last write in the RUNNING-claim sequence (rb-323/guard-403). `session.py` REFUSES `RUNNING` (`REJECTED: … running-session-id`, rb-9643) when `running-session-id` is missing or names another session: go back and run the triple-write, never hand-write `agent-state`. Rationale: core/config/rationale/start-runner-claim-and-body-fork.md)

     **HALT ON NON-ZERO EXIT (F1, 2026-05-20)** — if the script exits non-zero
     (write permission error, _paths.sh resolution failure, daemon endpoint
     error, etc.), STOP. Do NOT proceed to `/boot`. State remains IDLE; the
     observer-paired signals seeded above are harmless (fresh heartbeat at
     IDLE means nothing to observers). Display:
     > Cannot transition agent `<agent-name>` to RUNNING (session-state-set.sh
     > exited non-zero). The agent stays IDLE; investigate stderr above and
     > retry `/start <agent-name>`. Without this halt, `/boot` would read
     > state=IDLE and abort with "Agent is stopped" — confusing failure mode.
   - Bash: `printf '%s' '{"entry_type":"state_update","content":"loop start: /start flipped IDLE->RUNNING (loop-exhaustion-fence streak baseline)","phase":"start"}' | MIND_AGENT=<agent-name> bash core/scripts/execution-diary.sh append || echo "WARN: diary baseline append failed (non-fatal)"`
     (Fence streak baseline: `/stop`+`/start` in one terminal keep the SID, so
     without this entry a restart inherits the pre-stop turn-end streak. After
     the halt; non-fatal. Rationale (WHY a diary entry at /start):
     core/config/rationale/start-diary-baseline.md)
   - (Watchdog setup is no longer needed at /start. The agent-watchdog runs
     as a periodic probe from `iteration-close.sh` productivity-check phase —
     `agent-watchdog.py --tick`. State persists across iterations via
     `agents/<agent>/session/watchdog-prev-state.json`. Cross-platform; no daemon,
     no PID file, no /start spawn. Add new probes to `build_probes()` in
     `core/scripts/agent-watchdog.py`.)
   - Bash (deterministic hand-off marker — mirrors `iteration-close.sh`'s loop-reentry imperative):
     `if MIND_AGENT=<agent-name> bash core/scripts/session-signal-exists.sh stop-requested; then echo "═══ /start COMPLETE — <agent-name> STOP PENDING ═══"; echo "NEXT ACTION REQUIRED: invoke Skill(aspirations-graceful-stop) NOW, not Skill(boot) — a stop was raised during /start."; else echo "═══ /start COMPLETE — <agent-name> RUNNING (autonomous) ═══"; echo "NEXT ACTION REQUIRED: invoke Skill(boot) NOW — the non-optional terminal step of autonomous /start. Do NOT summarize what /start did and do NOT ask the user to confirm booting; invoking /start WAS the authorization."; fi`
   - **Invoke the Skill the marker names — this turn's terminal action, not an offer.** Autonomous `/start` from IDLE ALWAYS chains into it, unconfirmed (only UNINITIALIZED first-boot gates — `start-phase-c.md` C1.9). Ending on a summary or a question strands the agent RUNNING-but-not-looping, or its stop unhonored.
# Rationale (WHY it branches): core/config/rationale/start-handoff-stop-route.md

### UNINITIALIZED (agent-state doesn't exist or <agent>/ doesn't exist)

# Rationale: core/config/rationale/start-runner-claim-and-body-fork.md — The UNINITIALIZED first-boot ceremony (Phase A-0 t

**Read `core/config/start-uninitialized-ceremony.md` and follow it in order**




**Read `core/config/start-phase-c.md` and follow the section matching the mode
confirmed above** (Reader / Assistant / Autonomous) — it holds the full first-boot
sequence for all three modes.

## Chaining
