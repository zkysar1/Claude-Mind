# Rationale — aspirations-state-update: notes moved out of the skill

Each section below holds comment text that used to sit inline in
`.claude/skills/aspirations-state-update/SKILL.md`. It was moved word for word (indentation
kept) so the skill, which the loop loads on every goal close, carries only what the model acts on.
The steps, commands and branches stayed in the skill; read this file when you need the reason.

## Step 4.5: why the guard exists and why it keys on the box-local log

```text
# Step 8.12 fires the outcome-observation hook for non-routine outcomes only.
# Routine-only sessions would otherwise skip the hook indefinitely and leave
# outcome-metrics.yaml silently stale (20-day window observed 2026-04-24 to
# 2026-05-14, see world/conventions/outcome-observation.md "Cadence Guarantee").
# This guard fires the same wrapper opportunistically when the hook has not
# run on THIS BOX for > 24h. Wrapper exits 0 unconditionally — fail-open.
#
# KEYED ON THE BOX-LOCAL INVOCATION LOG, NOT THE SHARED METRICS FILE (g-115-4879).
# This gate used to stat $WORLD_DIR/outcome-metrics.yaml — a WORLD-SHARED
# artifact — to decide whether to run a BOX-LOCAL action. On a multi-box fleet
# that is structurally dead: partners on other boxes keep the shared file fresh
# (measured updated_at two minutes before a probe on a box where the hook had
# NEVER run), so the staleness predicate is permanently FALSE on every box that
# is not the one collecting, and the guard never fires there. A guard that reads
# a SHARED artifact to decide a BOX-LOCAL action cannot work on a fleet.
#
# core/logs/outcome-observation-runs.jsonl is the right signal because it is
# box-local by construction (.gitignore'd, written by the wrapper on EVERY
# invocation), so its absence or age is genuine evidence about THIS box. Absent
# ⇒ fire: the hook has never run here, which was true on two boxes.
```

## Step 8 c.6: why the MDL scratch file lives under agents/<agent>/temp/

```text
                  # site, VERIFIED BLOCKED 2026-08-04 by alpha during
                  # g-306-183). This line used to say session/, reasoning that
                  # "session/ always exists (L1-clean)" — true about L1 path
                  # resolution, and irrelevant, because session-manifest-write-gate
                  # is a SEPARATE enforcement layer that BLOCKS any unregistered
                  # file under agents/<agent>/session/ in autonomous mode. The
                  # observed refusal: "session-manifest-write-gate (block,
                  # mode=autonomous): unregistered file 'mdl-existing-corpus.jsonl'
                  # under alpha/session/". So this advisory was structurally
                  # unreachable in autonomous mode for every agent — the step could
                  # only ever run by an agent improvising a different path.
                  # IDENTICAL defect to Step 8.5's, fixed there 2026-08-02 by
                  # g-115-4607 and left behind here: when you fix a blocked-path
                  # bug, grep the WHOLE file for the same path shape, because one
                  # skill can prescribe the same dead location at several steps.
                  # agents/<agent>/temp/ is the canonical agent temp store
                  # (core/config/conventions/temp-store.md) and carries no such gate.
```

## Step 8.5: why the insight file lives under agents/<agent>/temp/

```text
    # session-manifest-write-gate BLOCKS any unregistered file under
    # agents/<agent>/session/ in autonomous mode, and this scratch buffer was
    # never registered — so the path this step prescribed for its own dispatch
    # was refused on every deep close, on every agent. agents/<agent>/temp/ is
    # the canonical agent temp store (core/config/conventions/temp-store.md) and
    # carries no such gate. The wrapper takes any path via --insight-file, so
    # the buffer's location was never load-bearing; only session/ was wrong.
```

## Step 8.75: the positive-state claim note

```text
    # Positive-state claim discipline (verify-before-assuming.md
    # Positive File-State Claims): any file-state assertion the reflection
    # makes ("handoff.yaml reflects N", "X.jsonl was updated to Y") must be
    # backed by an in-turn Read. Belt-and-suspenders — the verify gate
    # (aspirations-verify Q1) is the hard check; this note is the advisory
    # reminder for reflection narratives. If a file-state claim appears
    # without a supporting Read in this turn, re-read before stating.
```

## Step 8.76: what the step scores, how the wrapper derives it, and the sampling-bias fix

```text
# SkillNet-inspired five-dimension quality scoring for the skill that
# just executed. Accumulates in meta/skill-quality.yaml as a rolling
# window of the last 20 evaluations per skill.
# Skipped by routine outcome early return (same as 8.75).
# Skipped when goal has no linked skill.
#
# Bash-enforced auto-derivation (g-248-34, rb-428 pattern): the wrapper
# computes 4-of-5 dimensions mechanically from execution signals, and
# the LLM supplies ONLY cost_awareness (semantic retrieval-proportionality
# judgment that genuinely cannot be derived from counters).
#
#   Mechanical:     safety (from guardrail violations),
#                   completeness (from outcomes-met/total ratio),
#                   executability (from episode-chain count),
#                   maintainability (base → "good"; forged → registry lookup)
#   LLM residue:    cost_awareness
#
# See core/config/conventions/skill-quality.md for dimension definitions
# and core/scripts/skill-quality-score.py for derivation rules.

# Sampling-bias fix (skill-telemetry-signal-master-plan Layer 3, 2026-05-12):
# The original gate excluded routine outcomes AND null goal.skill, causing the
# pipeline to silently dry up when the workload shifted to recurring/infra
# goals (2026-04-16 silence root cause). Per the master plan, routine outcomes
# still produce mechanical quality signal — only cost_awareness (LLM judgment)
# is skipped; everything else fires. Null goal.skill on a non-routine outcome
# now surfaces as an explicit warning (goal-creation gap upstream).
#
# Name canonicalization: skill-quality-score.py strips leading "/", drops
# post-whitespace, validates against canonical name list. LLM passes goal.skill
# raw — no pre-normalization needed. See rb-885, guard-535.
```
