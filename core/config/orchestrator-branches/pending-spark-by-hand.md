# Orchestrator Phase -0.5c.2 by hand: the pending Phase-6 spark sentinel

Read from `.claude/skills/aspirations/SKILL.md` Phase -0.5c.2 only when the entry battery's
`pending_phase_6_spark` line says `decision: unknown`, or the battery errored. On every other
entry the battery decides fire, skip, clear-expired or clear-routine itself, through
`spark-fire-dedup.py`'s `decide()`, and its dispatch text is the protocol. Moved here word for
word from the skill on 2026-12-22 (LLM-reduction item 384), so an iteration does not load it.

```
# Phase -0.5c.2: Pending Phase-6 Spark Sentinel (g-115-1174)
# Consumes the `pending_phase_6_spark` WM slot, written by recurring-close.sh (EARLY, before the
# four phases) and by iteration-close.sh do_state_update (non-recurring deep closes).
# PRESENCE IS NOT COMPLETION: test a close with achievedCount, never this slot (occ127).
# Both producers also emit a stdout imperative; spark-fire-dedup makes in-turn firing + sentinel
# consumption idempotent. Sentinel-lifecycle pattern (rb-428): wm-read → if non-null → action →
# clear via `echo null | verified-wm-set.sh`, which reads the slot back (g-115-3698). One-shot; all four clears below.
# Rationale (WHY two producers, and the history g-115-2416 / g-115-2848 / g-115-2839 / g-115-2404): core/config/rationale/aspirations-orchestrator-phase-notes.md § Phase -0.5c.2 producers
# Rationale (WHY the sentinel outlives a backgrounded close, why each clear is read back, why a deep sentinel is never cleared on its TTL): core/config/rationale/pending-phase-6-spark-consumer.md
signal = Phase -0.5a0 battery payload for pending_phase_6_spark
         (fallback only if battery errored: Bash: wm-read.sh pending_phase_6_spark --json)
IF signal is not null:
    expires_at = signal.get("expires_at")
    now_iso    = current ISO timestamp
    expired    = (expires_at is set AND now_iso > expires_at)
    # A deep sentinel is never cleared on its TTL alone (guard-2620).
    # The dedup check below reads the firing record, so it tells a slow close from a stale sentinel; it runs first.
    IF signal.outcome == "deep":
        # Dedup against the fast-stdout-path double-fire (g-115-1203): "skip" = the in-turn spark already consumed
        # it (expected even on a fire minutes before set_at); "fire" = bg-timeout path; any error prints "fire".
        # ONE bash call; the helper must not spawn `bash wm-*.sh` itself (rb-225/rb-247 hang).
        # Rationale (WHY each flag exists: g-115-1404, g-115-3351, g-115-9998, g-115-4201, g-115-13639): core/config/rationale/aspirations-orchestrator-phase-notes.md § Phase -0.5c.2 dedup flags
        Bash: dedup=$(bash core/scripts/wm-read.sh spark_fired_session --json | py -3 core/scripts/spark-fire-dedup.py check {signal.goal_id} --sentinel-set-at "{signal.set_at}" --producer "{signal.producer}" --occurrence-start "{signal.occurrence_started_at}" --diary-file "agents/$MIND_AGENT/session/execution-diary.jsonl" --consumed-at "$(date +%Y-%m-%dT%H:%M:%S)")
        IF dedup == "skip":
            Output: "▸ PENDING-PHASE-6-SPARK: dedup-skip for {signal.goal_id} — spark already fired in-turn (fast-stdout path) at/after this sentinel's set_at; clearing sentinel without re-firing (g-115-1203 / g-115-1404; expired={expired})"
            Bash: `echo 'null' | verified-wm-set.sh pending_phase_6_spark`
        ELSE:
            # "fire" — bg-timeout path: fire Phase 6 spark; the sentinel carries goal_id + source + summary.
            Output: "▸ PENDING-PHASE-6-SPARK: outcome=deep for {signal.goal_id} — firing Skill(aspirations-spark) before precheck (expired={expired})"
            invoke /aspirations-spark with: goal_id={signal.goal_id},
                                            source={signal.source},
                                            outcome_class=deep,
                                            summary={signal.summary}
            # Clear AFTER spark dispatch (one-shot).
            Bash: `echo 'null' | verified-wm-set.sh pending_phase_6_spark`
    ELIF expired:
        # A non-deep sentinel owes no spark, so its age only picks the log line.
        Output: "▸ PENDING-PHASE-6-SPARK: expired (set {expires_at}, age > 60min) — clearing without action"
        Bash: `echo 'null' | verified-wm-set.sh pending_phase_6_spark`
    ELSE:
        # outcome=routine — Phase 6 is skipped by the standard skip-rule.
        # Clear silently; the sentinel just records the close attempt.
        Output: "▸ PENDING-PHASE-6-SPARK: outcome=routine for {signal.goal_id} — Phase 6 skipped per skip-rule, clearing sentinel"
        Bash: `echo 'null' | verified-wm-set.sh pending_phase_6_spark`
    # Continue to Phase -0.5e.0.
```
