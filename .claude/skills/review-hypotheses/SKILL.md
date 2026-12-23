---
name: review-hypotheses
description: "Resolves open hypotheses whose horizons have elapsed, extracts lessons from each outcome, calculates per-category accuracy stats, and generates a calibration report. Use whenever the aspirations loop hits the hypothesis-review cadence, the user says \"how accurate are my predictions\" or \"review my hypotheses\", or enough hypotheses have reached their horizon to warrant a batch resolve. Modes: --resolve, --learn, --accuracy-report, --full-cycle, --category-comparison."
user-invocable: false
triggers:
  - "/review-hypotheses"
parameters:
  - name: mode
    description: "--resolve, --learn, --accuracy-report, --full-cycle, --category-comparison"
    required: false
execution_history:
  total_invocations: 0
  outcome_tracking:
    successful: 0
    unsuccessful: 0
    success_rate: 0.0
  last_invocation: null
  known_pitfalls: []
  reconsolidation_trigger: "After 10 invocations with declining success rate, trigger skill review"
companion_scripts: [core/scripts/recent-completions-packet.sh]
conventions: [pipeline, aspirations, tree-retrieval, reasoning-guardrails, pattern-signatures]
minimum_mode: assistant
revision_id: "skill-bootstrap-review-hypotheses-9490ec"
previous_revision_id: null
---

# /review-hypotheses — Hypothesis Review & Resolution Engine

Two-phase design: **resolve** (detect outcomes, move records, record results) and **learn** (reflect on outcomes, extract patterns). These phases are separated so that `/boot` can resolve without triggering learning, and `/aspirations` goals can learn from freshly resolved data without re-checking resolution sources.

## Parameters

- `--resolve` — Check resolution status, move active→resolved, record outcomes. **Does NOT call /reflect.** Sets `reflected: false` on each record.
- `--learn` — Find resolved records with `reflected: false`, call `/reflect --on-hypothesis` for each, set `reflected: true`.
- `--accuracy-report` — Generate accuracy statistics across all resolved hypotheses
- `--full-cycle` — `--resolve` + `--learn` + `--accuracy-report` + `/reflect --full-cycle` + spark check
- `--category-comparison <cat1> <cat2>` — Compare accuracy between two categories
- `--hypothesis <id>` — Check a specific hypothesis
  - When called as a goal's skill (from aspirations loop), returns one of:
    - `CONFIRMED` — hypothesis confirmed (move pipeline file to resolved/)
    - `CORRECTED` — hypothesis disconfirmed (move pipeline file to resolved/)
    - `PENDING` — not enough evidence yet (goal stays pending for retry)
    - `EXPIRED` — past resolves_by deadline (move pipeline file to archived/)
- No args → default to `--resolve`

---

## Step 0: Load Conventions

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

---

## Modes: read the one you run

Each mode's procedure lives in its own file, read only when that mode runs, so a load in one mode does not carry the others (LLM-reduction item 65). After Step 0, Read the file for your mode and follow it as if it stood here:

| Mode | File |
|---|---|
| `--resolve`, `--hypothesis <id>`, or no mode | `core/config/review-hypotheses-modes/resolve.md` (Mode 1) |
| `--learn` | `core/config/review-hypotheses-modes/learn.md` (Mode 2) |
| `--accuracy-report`, `--category-comparison` | `core/config/review-hypotheses-modes/accuracy-report.md` (Mode 3) |
| `--full-cycle` | Mode 4 below, which runs Modes 1 to 3 in turn, each from its file |

---

## Mode 4: Full Cycle (`--full-cycle`)

The comprehensive weekly review. Chains all modes plus deep reflection and replay.

```
1. invoke /review-hypotheses --resolve       (detect outcomes — idempotent if already done)
2. invoke /review-hypotheses --learn         (reflect on unlearned — idempotent if already done)
3. invoke /review-hypotheses --accuracy-report
4. invoke /reflect --full-cycle               (pattern extraction, calibration, replay)
5. Run spark check for new aspirations/goals
6. Propose strategy adjustments to /aspirations evolve
Bash: echo "review-hypotheses phase documented"
```

**Idempotency note:** If `/boot` already ran `--resolve` this session, step 1 is a no-op (nothing new to resolve). If aspiration goals already ran `--learn`, step 2 is a no-op (all records already reflected). The full-cycle still adds value via steps 3-6 which operate at the aggregate level.

---

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.

## Chaining

- **Called by**: `/aspirations` (as goal skill for hypothesis goals, `--resolve`/`--learn` for batch ops), `/boot` (`--resolve` only for catch-up)
- **Calls** (by mode):
  - `--resolve`: None (standalone — detects outcomes, records results)
  - `--learn`: `/reflect --on-hypothesis` (for each unreflected resolution)
  - `--full-cycle`: `--resolve`, `--learn`, `--accuracy-report`, `/reflect --full-cycle` (which includes `--batch-micro`)
- **Feeds into**: `/aspirations evolve` (strategy recommendations)
- **Updated by**: `/reflect` (provides patterns and strategies back)
