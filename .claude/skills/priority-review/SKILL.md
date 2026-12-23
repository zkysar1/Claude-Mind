---
name: priority-review
description: "Shows the priority dashboard (all active aspirations ranked by aggregate goal score) and lets the user interactively reorder priorities to update the aspiration queue. Use whenever the user says \"what are you working on next\", \"re-rank my priorities\", \"show me the priority dashboard\", \"show the queue\", or invokes /priority-review directly. Closes the feedback loop between autonomous goal selection and user strategic direction. Valid in any mode including reader."
user-invocable: true
triggers:
  - "/priority-review"
tools_used: [Bash, Read, Edit]
conventions: [aspirations, goal-selection]
companion_scripts: [core/scripts/priority-dashboard.sh]
minimum_mode: reader
revision_id: "skill-bootstrap-priority-review-3714f6"
previous_revision_id: null
---

# /priority-review — Aspiration Priority Dashboard

Shows all active aspirations ranked by aggregate goal score, and lets the user
reorder priorities interactively. Closes the feedback loop between autonomous
aspiration creation and user intent.

**Hybrid skill**: user-invocable AND agent-callable (from `/respond`). Valid from ANY state.
In reader mode: display only (no updates). In assistant/autonomous: full reordering.

**Related**: This is the user's anytime portfolio **pull**. See
`.claude/skills/fresh-eyes-review/SKILL.md` for the every-25-goals scheduled
**push** that asks the Self + portfolio meta-questions together. Priority
ranking changes flow naturally from either entry point.

## Sub-commands

```
/priority-review                    — Show dashboard, accept reordering
/priority-review <user-input>       — Process priority feedback directly (from /respond routing)
```

## Phase 0: Load Conventions

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Phases 1 to 2: Gather, Mismatch Check and Render (script)

```
Bash: priority-dashboard.sh build
dash = JSON output
```

`core/scripts/priority-dashboard.py` does all three phases:

- **Gather**: both queues' active aspirations (`aspirations-read.sh --active-compact`,
  `agent-aspirations-read.sh --active-compact`), the full `goal-selector.sh select`
  ranking (aggregate score per aspiration = the sum of its ranked goals' scores),
  pending `type: priority-review` questions, and `meta-read.sh improvement-velocity.yaml`
  for the OHS delta (g-245-03): the signed sum of numeric `ohs_delta_since_previous_ohs_run`
  over an aspiration's completed goals, `n/a` when none is numeric.
- **Score-priority mismatch** (g-244-19): pipes `{asp_id, priority, score}` for every
  active aspiration, both queues, to `priority-review-mismatch.sh`, which keeps
  `meta/priority-review-mismatch-history.yaml`. It flags an aspiration whose aggregate
  score exceeds the HIGH-priority median for 3+ review periods (a call counts as a new
  period only 20 h or more after the last; fewer than 3 HIGH aspirations means no median).
  A flag means either bump the priority or revisit the score formula; the user decides.
  An all-zero payload is not sent (`mismatch_skipped`).
- **Render**: `dash.text` is the dashboard. World rows sort by aggregate score (what the
  selector would pick next) with Pri, ID, Title, Goals (completed/total + recurring),
  OHS Δ and Source (user/agent); agent-local rows follow, numbered on; `NEW` marks an
  aspiration created this session; a pending priority-review question puts "Priority
  review requested — your input shapes what I work on next." above the table; a flagged
  row gets an indented "Δ priority candidate" sub-line.

Keep `dash.world` + `dash.agent` (each row has `rank`, `id`, `priority`) to map the
user's rank numbers in Phase 4, and `dash.pending_question_ids` for its closing step.
A non-empty `dash.failures` names a read that failed; the dashboard still draws from
the rest, so say which read failed under it.

## Phase 3: Present

Output `dash.text` to the terminal.

IF the skill was called with user input already (from `/respond` routing with arguments):
  Skip presentation — go directly to Phase 4 with the provided input.
  (The user already saw the context in conversation; showing the full dashboard is redundant.)

IF mode is `reader`:
  Output the dashboard, then: "Read-only mode — switch to assistant or autonomous to reorder."
  DONE — skip Phases 4-5.

## Phase 4: Process User Input

Parse the user's natural language reordering intent. Common patterns:

| User says | Interpretation |
|-----------|---------------|
| "asp-125 should be HIGH" | Set asp-125 priority to HIGH |
| "make asp-125 HIGH, asp-131 LOW" | Set multiple priorities |
| "drop 8 to LOW" | Use dashboard rank number, set to LOW |
| "swap 2 and 5" | Exchange priorities of ranked items 2 and 5 |
| "1 is most important" | Confirm rank 1 as HIGH (may already be) |
| "looks good" / "confirm" | No changes — mark pending question as answered |
| "asp-125 is more important than asp-126" | Set asp-125 priority >= asp-126's; if equal, bump asp-125 up |

For each priority change:

```
1. Apply the priority change directly — field-merge, no read-modify-write needed:
   Bash: aspirations-update.sh {asp-id} priority {new-priority} --source world
   # Positional <asp_id> <field> <value>. The daemon (update_aspiration) merges
   # ONLY the named field — `asp[field] = value` — preserving all other
   # aspiration fields. The pre-2026-05-14 stdin full-replacement form is retired.
   # --source world: this path handles WORLD-queue rows (the dashboard's agent-local
   # rows route through agent-aspirations-update.sh, which forces --source agent).
```

After all updates:

```
FOR EACH id in dash.pending_question_ids:
  Bash: pending-questions-close.sh --agent {agent} --id {id} --answered-by user --rationale "{summary of changes}"
```

## Phase 5: Confirm and Record

```
1. Show updated ranking (`priority-dashboard.sh build --no-mismatch`, fresh data; the detector already ran this period):
   "Updated priorities:"
   {new dashboard}

2. Post to decisions board (single source of observability — the board post
   is cross-agent visible and archived; a separate journal-add here was
   redundant AND was silently failing on the argv form, since journal-add.sh
   requires stdin JSON):
   Bash: echo "Priority review: <summary of changes>" | bash core/scripts/board-post.sh --channel decisions --type decision --tags priority-review
   # Plain text on stdin: board-post.sh refuses a JSON body (rc 1) without --allow-json-body.

3. Output: "Priorities updated. These changes take effect on the next goal selection cycle."
Bash: echo "priority-review phase documented"
```

## Chaining

- **Called by**: User (`/priority-review`), `/respond` (priority directive routing)
- **Calls**: `load-aspirations-compact.sh`, `aspirations-read.sh`, `agent-aspirations-read.sh`, `goal-selector.sh`, `aspirations-update.sh`, `agent-aspirations-update.sh`, `board-post.sh`, `journal-add.sh`
- **Reads**: `pending-questions-read.sh` (priority-review questions), world aspiration compact data, agent aspiration data
- **Modifies**: Aspiration priorities in world queue (via `aspirations-update.sh`) and/or agent queue (via `agent-aspirations-update.sh`), pending-questions status, decisions board, journal

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
When called mid-loop (`/respond` priority routing), the terminal action is
`aspirations-update.sh`, `journal-add.sh`, or `board-post.sh`. Never end with a
text summary of reorderings.
