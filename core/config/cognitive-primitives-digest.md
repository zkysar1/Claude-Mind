# Cognitive Primitives — Goal Creation from Observations

Extracted from `.claude/skills/aspirations-execute/SKILL.md`. Loaded on-demand via
`load-cognitive-primitives.sh` when the agent needs to file an Investigate, Idea,
Maintain, or Cross-Agent Insight goal. `Unblock` goes through `CREATE_BLOCKER`
(its own digest — `load-create-blocker-protocol.sh`), never here.

During ANY phase the agent notices things. A goal is for work that would be lost
without one:

- **A step of the goal you hold is done there.** Its read, the fixes the read found,
  the merge, the check of the result, the clean-up: never a goal of its own.
- **A repair of a few minutes is made now.**
- **One event is one goal at most.** The kinds below are alternatives, not a set.
- **An Investigate or Idea goal is filed MEDIUM**, which keeps it as an idea until it
  is needed. `HIGH` means needed now: somebody outside the fleet is being hurt, money,
  security or data is at risk, the owner asked for it, or work in flight cannot finish
  without it. The fleet's own tools: only when they have stopped work.

(Until 2026-12-26 this file said one event can spawn all five kinds.)

## Unblocking Goals — "Something is stuck"

Created exclusively by the CREATE_BLOCKER protocol (see
`create-blocker-protocol-digest.md`). Never create these manually — always go
through CREATE_BLOCKER so the blocker-create-gate.py structural checks and the
capability-gate.py participant validation fire.

## Investigation Goals — "Something seems off"

```
bash core/scripts/primitive-goal-file.sh investigate --asp <aspiration_id> [--source {source}] \
  --trigger {goal.id} --text "{observation}" --context "{what prompted this}" --category "{category}" \
  [--dedup-title "<2-3 tokens>" --dedup-description "<other tokens>"]
```

## Idea Goals — "What if we tried...?"

Same call with `idea`, `--text "{creative insight}"` and `--context "{expected benefit}"`.

The script files the fixed shape (MEDIUM, `participants: [agent]`, the
standard outcome, `origin_signal: <kind>:{goal.id}-<title tag>`, which the
origin-signal gate requires and the duplication gate keeps apart). The title
holds 80 characters. Exit 3 = a dedup match: nothing filed, matches printed.

## Maintain Goals — "I just fixed the framework itself"

For in-flight framework corrections the agent performs AS it notices them —
reverting a false auto-clear, patching a script, encoding a new guardrail,
cleaning up stale state. Unlike Investigate (work to be done), Maintain
represents work the agent JUST DID inline and needs proper encoding for.
Without a Maintain goal, the work lives only in ephemeral context — the
experience archive, spark, and tree-encoding pipeline never fire on it.

**Shared-surface collision check (BEFORE starting the inline fix — g-115-2616)**:
when the fix touches a SHARED framework surface (`core/`, `.claude/`,
`mind_api/` — anything sibling agents also patch), the filing-time duplication
gate cannot protect you: completed-Maintain filings are dedup-exempt by design
(g-115-836), and a concurrent partner fix is invisible inside the cross-box
sync horizon (pending-queue mirror lag, unpushed partner commits, laggy
team-state — all three gate anchor stores are box-local views; rb-3296). The
2026-07-18 double-implementation (g-115-2609/2610 vs g-115-2611: same rollback
fix built twice in a 5-minute window, 5-file merge conflict) happened entirely
inside that horizon. The interception point must come BEFORE the work, on the
one partition-surviving channel:

1. Read the coordination board for a matching in-flight fix:
   `board-read.sh --channel coordination --since 90m` — scan for
   `inline-fix-start` (or claim/status) posts naming the same file or symptom.
   The board lists only POSTED starts, and a peer's fix can already sit on
   origin as an unposted commit while this checkout lags (merges defer on a
   dirty tree, the fetch is throttled), so ALSO run
   `git fetch origin main && git log HEAD..origin/main --oneline -- <file>`:
   a non-empty result is a match too. Integrate it first
   (`iteration-push.sh --no-push`) and re-measure the symptom on THEIR text
   before editing (foxtrot's g-001-208 repeated origin's g-353-03 fix 24 min
   later, and the duplicate stalled every push behind a merge conflict).
2. On match: coordinate instead of duplicating — reply to the post, split the
   work, or stand down.
3. On no-match: post the one-liner BEFORE editing:
   `echo "inline-fix-start: <file-or-surface> — <symptom>" | board-post.sh
   --channel coordination --type status --tags "inline-fix-start,<surface-slug>"`

Cost is ~2 board calls. Box-local fixes (own agent dir, non-shared data) skip
this check.

File the Maintain goal BEFORE moving on, with `status: completed` already
set and `started` / `completed_date` timestamps matching the inline work.
The standard post-execution pipeline then encodes the learning properly.

```
bash core/scripts/primitive-goal-file.sh maintain --asp <aspiration_id> [--source {source}] \
  --trigger {triggering_goal_id_or_asp_id} --text "{what was fixed}" --context "{what was wrong}" \
  --fix "{what was changed}" --lesson "{guard-ID / rb-ID / rule-path}" --commit \
  [--commit-message "size-budget-override: <why>"]
```

It files the goal `completed` (`started` = `completed_date` = now, category
framework-maintenance, `origin_signal: maintain:<trigger>-<tag of this fix>`;
the duplication gate refuses a completed Maintain whose exact signal another
goal carries). `--commit` then runs `iteration-commit.sh --outcome deep` for it
in the same turn: a `completed` filing carries no commit, and `iteration-commit.sh`
no-ops on a routine close (guard-1275), so an inline edit outside a deep goal
stays dirty and DEFERS every merge while upstream touches the file (17 of 19
deferred merges named a `core/` file, one box, 2026-08-01 to 2026-10-04). Add
`--commit-message` when a budgeted hot-path file grew (`hot-path-size-budget.md`).

Place in `asp-001` (agent self-maintenance) or whichever aspiration houses
framework-maintenance work in your domain. The next iteration's state-update
will fire experience archival, spark, and tree encoding as if the goal had
been executed normally — because it was, just inline rather than claimed.
See `guard-148`.

## Cross-Agent Insight Goals — "This changes something for the other agent"

When execution reveals something that invalidates, constrains, or enables another
agent's work, post an insight trigger to the findings board. This is the reactive
influence channel — discoveries during execution reshape the other agent's strategy.

```
# Post insight trigger finding (see core/config/conventions/board.md
# "Insight Trigger Payload" for the full tag schema)
echo "Description of what was discovered and why it matters" | \
  bash core/scripts/board-post.sh --channel findings --type finding \
    --tags "insight_trigger,severity:<invalidates|constrains|enables|informs>,affects:<goal-id>,requires_action_by:<agent>,action_type:<re-scope|re-prioritize|investigate>,<category>"
```

**Severity guide:**
- `invalidates`: An assumption the other agent relies on is provably wrong
- `constrains`: The other agent's approach needs modification (but isn't wrong)
- `enables`: Something unblocked or became possible that the other agent should know about
- `informs`: Interesting finding — no immediate action needed

## Dedup rule (all types)

Before creating any primitive, check for existing pending/in-progress goals with
similar titles. Duplicates clog the queue and distort the scoring signals that
drive goal selection. Place in the RIGHT aspiration (read active aspirations,
pick best fit — asp-001 is the default agent self-maintenance home).
