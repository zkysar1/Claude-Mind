# Blocked-Sleep Recovery — Extracted Phase -0.5e

Loaded from `.claude/skills/aspirations/SKILL.md` (Phase -0.5e) on demand.
Common iterations (no blocked-sleep timer) never load this file — the SKILL.md
stub runs the cheap sentinel `idle-tick.sh` inline and only loads the digest
when the recovery body is actually needed.

Two distinct load points in the SKILL.md stub, with different preconditions:

- **Branch A entry** — `idle-tick.sh` emitted an `=== IDLE TICK ===` directive.
  `idle_tick_stdout` holds the directive; `wm-read.sh blocked_sleep_until`
  has NOT been called (the stub skipped it — the directive is sufficient).
- **Branch B entry** — `idle-tick.sh` returned empty AND the stub then ran
  `wm-read.sh blocked_sleep_until`, which returned a non-null ISO timestamp
  (checkpoint wake, residual, expired, or corrupt). `blocked_until_value`
  holds that timestamp; `idle_tick_stdout` is empty.

**DO NOT re-invoke `idle-tick.sh` or `wm-read.sh blocked_sleep_until` inside
this digest.** `idle-tick.sh` recomputes `REMAINING` on every call (a second
invocation would produce a different directive — see `idle-tick.sh` L56-82);
`wm-read.sh` mutates `accessed_at`, distorting WM aging. Each branch uses
only the input named for it above.

---

## Branch A — idle-tick emitted a directive

The directive in `idle_tick_stdout` names the exact Bash command to run.
Issue it verbatim. CRITICAL: always `interruptible-sleep.sh` (not plain
`sleep`) — the 1s stop-signal check is what lets `/stop` respond within
seconds instead of waiting up to 30min for the sleep to exit.

`idle-tick.sh` caps each sleep at 600s (`LIGHT_PRECHECK_CAP`). The directive
includes `CHECKPOINT_SLEEP=` (0=final, 1=midway) so Branch B on the next
entry knows whether to run a light precheck before re-entering backoff.
Persist CHECKPOINT_SLEEP to WM so the flag survives the turn boundary.

```
Parse CHECKPOINT_SLEEP from idle_tick_stdout (line containing "CHECKPOINT_SLEEP=")
echo '"{checkpoint_sleep_value}"' | Bash: wm-set.sh last_checkpoint_sleep
Bash: QUIESCENCE_SLEEP=1 bash core/scripts/interruptible-sleep.sh {sleep_duration_from_directive} (run_in_background=true)
RETURN
```

Turn ends. Harness exit-notification re-enters `/aspirations loop`. On
re-entry, Phase -0.5e runs again: if the timer expired, Branch B clears it
and the skill continues normally; if autocompact fired mid-sleep, idle-tick
re-emits a fresh directive for the new remaining.

---

## Branch B — post-sleep residual / checkpoint-wake / expired-timer

Possible causes at entry (stop-signal and no-timer cases are already handled
by the caller, so neither reaches this branch):
- (c) residual ≤60s — let idle-tick cap decided this, sleep inline;
- (d) sleep just completed — naturally, via wake-on-signal (exit 2), or by
  hitting the 600s cap (CHECKPOINT_SLEEP=1 on the prior cycle).

```
# Reads last_checkpoint_sleep; midway = checkpoint_flag == "1" AND remaining_seconds > 60.
# expired/corrupt null blocked_sleep_until, last_checkpoint_sleep, cooldown_active.
w = Bash: light-precheck-checkpoint.sh wake --until "{blocked_until_value}"

    # Case (d-midway): previous cycle was a 600s checkpoint and the timer
    # is still in the future. Run a LIGHT precheck pass (below) then
    # re-enter backoff for the residual. This is the session-47 fix for
    # "backoff silently disables framework health checks."
    IF w.case == "midway":
        Output: "▸ Light-precheck checkpoint — {w.remaining_seconds}s still remaining"
        # ─ LIGHT PRECHECK PASS ─
        # CRITICAL: every Bash call below MUST be a real script in
        # core/scripts/. Do NOT insert `aspirations-precheck.sh` —
        # aspirations-precheck is a Skill, not a script. Loading the
        # full precheck skill here would defeat the "cheap idle path"
        # design. If completion-runner coverage is needed during
        # backoff, extract a granular script first; don't reference
        # a non-existent file.
        Bash: session-signal-exists.sh stop-requested
        IF exit 0: continue to full skill body (Phase -1.4 will handle it)
        # Capability recheck sweep — aged [user]-routed blockers whose
        # failure_reason now matches an agent-provisionable skill get
        # auto-cleared, with an Investigate goal filed for the lapse.
        Bash: blocker-recheck.sh --max-age-hours {config.blocker_age_hours} --apply
        # Then one call decides the rest (rationale for each branch kept
        # below; the script makes the slot writes):
        # - resume: every known_blocker has a resolution. blocked_sleep_until,
        #   last_checkpoint_sleep and cooldown_active are set to null.
        # - quiet_cooldown (g-251-08): this wake came from productivity-cooldown
        #   (productivity-stop-gate.sh _write_blocked_sleep_until), not B7
        #   backoff. Cooldown is paced rest, not a blocker, so no "still
        #   blocked" notice: the user saw these blockers on the real B7 path.
        # - notify (C2: relocated from B7.1): still blocked, b7_notify is on and
        #   the last _all_blocked entry in proactive_escalation_log is at least
        #   proactive_escalation.blocker_age_hours old (or absent).
        # - wait: still blocked, nothing to send.
        # Every verdict but resume also sets last_checkpoint_sleep to null
        # (idle-tick re-sets it if needed).
        cp = Bash: light-precheck-checkpoint.sh decide
        IF cp.verdict == "resume":
            Output: "▸ Light-precheck cleared all blockers — resuming normal loop"
            # Fall through to Phase -0.5d / iteration body
        ELSE:
            IF cp.verdict == "quiet_cooldown":
                Output: "▸ Cooldown wake during productivity-paced rest — suppressing 'still blocked' notification (g-251-08)"
            ELIF cp.verdict == "notify":
                blocker_summary = cp.unresolved (id + reason + age_hours + unblocking_goal)
                Notify the user about the sustained blocker.
                (Check world/forged-skills.yaml for a skill whose triggers match "notify the user"
                and invoke it with a blocker-category payload:
                  subject: "{cp.subject}"
                  message: "During light-precheck on backoff wake:\n{blocker_summary}\n\nHighest-leverage user action: {most_impactful}"
                If no matching skill is registered, fall back to a participants: [agent, user] goal via
                aspirations-add-goal.sh. Never block on notification failure.)
                Bash: light-precheck-checkpoint.sh sent
            # Still blocked. Re-enter backoff for the residual remaining.
            Output: "▸ Blocker persists — re-entering backoff for residual {w.remaining_seconds}s"
            Bash: QUIESCENCE_SLEEP=1 bash core/scripts/interruptible-sleep.sh {w.sleep_seconds} (run_in_background=true)  # min(remaining_seconds, 600)
            RETURN

    # Case (c): residual ≤60s. FOREGROUND, same turn, so stop-hook Gate 2.6 never
    # fires and it stays BARE (no QUIESCENCE_SLEEP=1) BY DESIGN; the background
    # sleeps end the turn and MUST set it (g-115-2971).
    ELIF w.case == "residual":
        Output: "▸ Blocked-sleep residual {w.remaining_seconds}s — sleeping inline"
        Bash: interruptible-sleep.sh {w.remaining_seconds}
        IF exit code == 2:
            Output: "▸ Wake-on-signal (blocker-cleared or pq-resolved) — breaking backoff"
        # Any exit code (exit 2 included: nulling both WM slots; g-251-08 cooldown_active):
        Bash: light-precheck-checkpoint.sh clear

    # Case (d-final): timer expired.
    ELIF w.case == "expired":
        Output: "▸ Blocked-sleep timer expired — proceeding"
    ELSE:
        Output: "▸ Blocked-sleep slot corrupt ('{w.value}') — cleared"

# Every fall-through has cleared the three slots; the RETURN paths keep them.
```
