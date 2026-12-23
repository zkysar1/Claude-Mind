---
name: backlog-report
description: "Generates a complete sprint-planning backlog as copy-pasteable markdown: all aspirations, goals, scores, blockers, and user action items, written to {agent}/BACKLOG.md with a compact terminal summary. Use whenever the user says \"show me the backlog\", \"give me sprint planning material\", \"what's in the queue\", or needs pasteable content for a planning doc or standup. User-invocable AND agent-callable; valid in any mode including reader."
user-invocable: true
triggers:
  - "/backlog-report"
tools_used: [Bash]
conventions: [aspirations, goal-schemas, goal-selection, pipeline]
minimum_mode: reader
revision_id: "skill-bootstrap-backlog-report-d7df00"
previous_revision_id: null
---

# /backlog-report — Sprint Planning Backlog

Generates a complete, copy-pasteable markdown backlog of all aspirations, goals,
scores, blockers, and user action items. Writes `agents/<agent>/BACKLOG.md` and displays a compact terminal summary.

**Hybrid skill**: user-invocable AND agent-callable. Valid from ANY state.
Safe: read-only with respect to agent state (only writes the output file).

## Sub-commands

```
/backlog-report              — Generate full backlog report
```

## Phase 0: Load Conventions

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Phase 1: Run the Report

```
Bash: backlog-report.sh
```

The script does the whole report: it gathers, indexes, renders, scrubs, writes
`agents/<agent>/BACKLOG.md` (overwritten, a regenerated snapshot) and prints the
terminal summary. Relay that summary as it stands; it ends with the absolute
path of the written file. `--stdout` prints the report instead of writing it.

Exit 1 means nothing was written: a required read failed, or the credential
scrub could not be trusted. Say which (the script names it on stderr) and stop.

What the script reads, each through its framework wrapper (no direct JSONL
reads): `aspirations-read.sh --active` for BOTH queues (`--source world` and
`--source agent`), `goal-selector.sh select` and `goal-selector.sh blocked`,
`pending-questions-read.sh --status pending`, `pipeline-read.sh --stage active`,
and, optionally, `meta-read.sh improvement-velocity.yaml` (OHS deltas) and
`learning-ratio.sh` (the two header ratio lines: artifact scope and
`--scope goals`).

What the report holds, in order: header with both learning ratios; Your Action
Items (pending decisions, then actionable user-routed goals that are not
question carriers, with the historical-count note); Recommended Next Actions
(top 10 by score); Recurring Health (non-terminal recurring goals, a null
`lastAchievedAt` counting as infinitely overdue); one section per active
aspiration with its OHS delta; Blocked Goals (bottlenecks with downstream
goals, then each non-empty reason group); Hypotheses Ready to Test (a null
`resolves_no_earlier_than` is testable); and the summary footer. The column,
truncation and sort rules live in `core/scripts/backlog-report.py`, pinned by
`core/scripts/tests/test_backlog_report.py`.

### The credential scrub (g-115-5997)

The report is rendered from aspiration records, which are not git-tracked,
into a file that is, so the render is where a credential-shaped string in a
goal record would cross into git history. The script replaces every match of
the secret scanner's own `patterns=` line (read from
`check-no-hardcoded-secrets.sh` at run time, one source for both sinks,
guard-1280) before the write: a GitHub token becomes `[REDACTED-GITHUB-TOKEN]`
and an AWS key id becomes `AKIA-REDACTED-<last 4>` (the last four are the
handle goal records use for a key, and are not a credential). It refuses to
write when the pattern is missing, matches the empty string, or fails to redact
a synthetic token. A hit is reported in the summary
(`⚠ N credential-shaped string(s) redacted`) so the operator learns the source
records are dirty.

Do NOT add `agents/<agent>/BACKLOG.md` to `allowed_path()` in the scanner
instead. That blinds the scanner to every future secret rendered into this
file. The scrub closes the path, not the corpus: the source store is a live
queue that any agent or peer deployment writes to, so a clean scan today says
nothing about the next render.

## Chaining

- **Called by**: User directly (`/backlog-report`), OR by agent during RUNNING state
- **Calls**: No other skills — only `backlog-report.sh`, which reads through the framework scripts listed in Phase 1
- **Modifies**: Writes/overwrites `agents/<agent>/BACKLOG.md`

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
When called mid-loop (agent mode), the terminal action is the `backlog-report.sh`
call that writes BACKLOG.md. Never end with a text summary after it.
