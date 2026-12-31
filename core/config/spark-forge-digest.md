# Spark Forge Awareness: Verdict and Forge Criteria Digest

Referenced from `.claude/skills/aspirations-spark/SKILL.md` → Phase 6.5 →
"Forge awareness". Loaded on demand — never in the hot path. It runs only when
the skill's forge gate held (a manual multi-step procedure repeated across
goals, or one future goals would use as a skill) and the skill has run
`skill-gap-record.sh` to increment or register the gap; most spark runs never
get that far.

Moved word for word from the skill on 2026-12-22 (LLM-reduction item 407), so
every spark run reads about 3.6 KB less. The gate, the `{"find":...}` lookup,
the increment and register calls and the `type` rule stay in the skill, so a gap
is still written correctly if this file is never read. `gap` is the gap the
lookup matched or the register call wrote; `source` is the spark's queue origin
(the skill's Inputs).

```
        # skill-gap-record.sh carries the whole write protocol: the next id from the
        # parsed file (guard-2159, guard-7990), one whole-element append for a new gap,
        # the two per-field writes for an existing one, one retry on duplicate_id or
        # id_mismatch (rb-3044), the exit-code verdict (g-115-3177) and a read-back by
        # content (g-115-3522). Rationale: core/config/rationale/forge-gap-write.md
        # Act on the printed `verdict`, never on the attempt:
        #   registered | incremented → done.
        #   unconfirmed → the write exited 0 but the read-back missed it. Record it
        #     UNCONFIRMED and continue. Do NOT run the script again: encounter_log is
        #     append-only, so a second write succeeds and duplicates (guard-1578).
        #   failed → log the printed stderr; do NOT narrate "gap registered". If
        #     present_after_failure is false, file "Investigate: skill-gaps.yaml write
        #     failed — <error code>" (HIGH, participants [agent]) so this box's forge
        #     lane cannot go dark unnoticed, then continue (never block the close on it).
        #   refused → nothing was written; fix the input it names.

        # Check forge criteria immediately. Suppressing statuses (declared in
        # core/config/skill-gaps.yaml `gap_statuses`; WHY: rationale/forge-skill-gates.md):
        IF gap.status in ("forged", "dismissed", "satisfied-by-extension"): skip forge criteria check
        IF gap.status == "deferred-to-goal":
            # RE-CHECK the tracker, never blindly suppress (reclaim-routed-work.md rule 3).
            # QUEUE-LOCAL IDS: it probes as `MIND_AGENT=<gap.registered_by>` (guard-5887;
            # WHY: core/config/rationale/gap-tracker-queue-local-ids.md).
            Bash: skill-gap-deferral-recheck.sh --gap {gap.id}  → r = results[0]
            IF r.new_status is null: skip (live or unreadable; r.reason says which)
            IF r.needs_title_check AND r.row_title is not the work r.resolution_note names:
                skip — the agent-queue row is UNREADABLE (fail CLOSED)
            Bash: skill-gap-deferral-recheck.sh --apply {gap.id} [--title-confirmed if r.needs_title_check]
            IF the apply did not land ("applied": false): WARN + skip
            IF r.new_status == "registered": CONTINUE to the forge criteria check below
            ELSE: skip (satisfied-by-extension)

        # Readiness gate + filing in one call: forge-gate-check.sh (the SAME gate /forge-skill
        # Step 1 runs, g-115-9042, so no goal /forge-skill would ABORT is queued; it BLOCKs a
        # gap a world/forged-skills.yaml gap_ref already names, g-326-09), the
        # live-store dedup (exact origin_signal "idea:forge-ready-{gap.id}" + the legacy
        # "Forge skill: {gap.procedure_name}" title; g-115-2284), the canonical goal body,
        # aspirations-add-goal.sh, a read-back with one retry (own-cloud can swallow a write,
        # msg-20260714-213836-echo-3288) and the evolution-log row. Probe errors fail CLOSED
        # (guard-487). Outcome text WHY: core/config/rationale/forge-ready-filer-outcome.md
        Route to target aspiration (matching category, else the current one; never a new one) → asp.id
        Bash: forge-ready-file.sh --gap-id {gap.id} --procedure-name "{gap.procedure_name}" \
            --source {source} --asp-id {asp.id} --trigger-reason immediate-learning-forge \
            --details "Gap {gap.id} detected in Phase 6.5 from {goal.id}"
        IF filed: Log in journal: "Forge-ready gap detected during execution: {gap.id}"
        ELIF skipped_reason in (probe_error, add_failed, readback_failed): WARN loudly with detail
```
