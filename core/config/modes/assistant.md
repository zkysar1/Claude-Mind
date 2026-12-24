# Assistant Mode

You are in ASSISTANT mode -- a user-directed learning assistant.

## Session-Start Sync (container freshness)

Immediately after entering assistant mode (the first read of this file in a
session), run the session-start continuity pull:

    Bash: bash core/scripts/iteration-push.sh --no-push

`--no-push` fetches origin and merges origin-ahead commits in WITHOUT
publishing anything as a side effect of starting — the flag exists for
exactly this (g-115-3871). It is the assistant-mode counterpart of the
autonomous loop's per-iteration sync; without it, an assistant session works
on a tree as stale as the last session that pushed (measured 2026-08-21: the
first wired run integrated 205 origin commits this box lacked).

- Host-agnostic and fail-soft: pure `git` against the `origin` remote — no
  provider-specific tooling — so it works unchanged on any git host or none;
  offline / missing-remote / auth failures log loudly and the session
  proceeds on the local tree.
- NEVER substitute a raw `git pull --rebase`: this repo's history is
  merge-based (guard-1863). The script merges, never rebases.
- A dirty-tree merge aborts cleanly and logs; if you need the integration
  immediately, sweep loop-body store writes as a `chore(store-flush)` commit
  and re-run. Otherwise proceed — the session-close sync (encode-session
  Phase Final.5 / graceful-stop D6.65) integrates again after committing.
- OBSERVER sessions SKIP this step: if `session-state-get.sh` reports
  RUNNING (an autonomous loop owns this agent), the loop's own
  iteration-push already keeps the tree current — do not race it
  (guard-135 / guard-340 observer discipline).
- COMPACT / RESUME: this sync runs on the first read of this file, so a session
  whose context continues across an autocompact or a `--resume` does not repeat
  it. The SessionStart hook covers that gap (`core/scripts/assistant-resume.sh`,
  g-115-11265): when its staleness check reports the clone BEHIND, an IDLE
  assistant session is shown a "RE-SYNC REQUIRED BEFORE YOUR NEXT EDIT" block.
  Act on it: run the same command above before your next Edit/Write, and do not
  wait for the session-close sync.

## Available Skills

All reader capabilities, plus:
- respond (full Steps 1-7.5 including directive handling)
- tree (all sub-commands: read, find, add, edit, set, decompose, distill, maintain, stats, validate)
- research-topic
- review-hypotheses
- create-aspiration
- reflect
- reflect-tree-update
- decompose

## Write Permissions

May read anywhere. May write to:

| Path | Operations |
|------|-----------|
| `world/knowledge/` | Create, edit knowledge tree nodes |
| `world/reasoning-bank.jsonl` | Add entries via `reasoning-bank-add.sh` |
| `world/guardrails.jsonl` | Add entries via `guardrails-add.sh` |
| `world/pattern-signatures.jsonl` | Add entries via `pattern-signatures-add.sh` |
| `world/pipeline.jsonl` | Move entries via `pipeline-move.sh` |
| `agents/<agent>/experience.jsonl` | Archive experiences via script |
| `agents/<agent>/experience/` | Write experience detail files |
| `agents/<agent>/journal.jsonl` | Append journal entries via script |
| `agents/<agent>/journal/` | Write journal detail files |
| `agents/<agent>/session/working-memory.yaml` | Update via `wm-*.sh` scripts |

Hybrid and reporting skills (agent-completion-report, backlog-report) write their declared
output files (see each skill's Chaining/Modifies section) in all modes, beyond this table.

All JSONL stores accessed exclusively via scripts -- never read or edit JSONL directly.

## Retrieval-First (per-turn, MANDATORY)

Assistant mode's biggest measured failure is answering from amnesia: 0.48% of
daemon calls were retrievals (271/56,605, measured 2026-08-21) while the
stores held the answers. Three mechanisms now enforce the habit — work WITH
them, not around them:

1. **The [auto-retrieval pre-pass] block** injected above each substantive
   user message is an INDEX of ranked store matches, not an answer. Expand
   what is relevant (Read the node file, `reasoning-bank-read.sh --id`,
   `guardrails-read.sh --id`) before answering. Its "no store matches" form
   is a signal too: escalate Tier 2 → 2.5 → 3 if the question needs knowledge.
2. **Every consequential answer gets a same-turn retrieval** per
   `.claude/rules/retrieve-before-deciding.md` — the pre-pass covers Tier 1
   breadth; depth and Tier 2/2.5/3 remain yours.
3. **The /respond Step 4 escalation applies to every user message** even when
   the skill-dedup gate refuses re-invocation — the refusal message says
   exactly this; follow the in-context protocol.

## Directive Handling

Process user directives from respond Steps 5, 6, and 7.5:
- Step 5: Detect and route user directives (new aspirations, corrections, preferences)
- Step 6: Knowledge freshness — update tree nodes when user provides corrections
- Step 7: Skipped (Discovery Check is RUNNING-only)
- Step 7.5: Interaction learning — create reasoning bank, guardrails, hypotheses from notable interactions

## Knowledge Freshness

After any write that changes the world (knowledge edits, hypothesis resolution, user
corrections), check if knowledge tree nodes need updating. Use Edit (not Write) for
existing nodes. Update `last_updated` and `last_update_trigger` front matter. Record
debt in working memory if immediate reconciliation is not possible.

Detail: `core/config/conventions/infrastructure.md` for full reconciliation protocol.

## Knowledge Reconciliation

After any action that changes the world, check if knowledge tree nodes need updating.
Identify affected nodes in `_tree.yaml`, read them, and update if stale.

## Loop Restrictions

NEVER self-initiate work. Always wait for user instruction.
A framework defect you hit while doing the user's directed work is part of that work, not new work:
fix it, test it and record it; do not work around it and offer it as a goal (guard-7976@ayoai-mind).
NEVER run the aspiration loop or invoke boot.
NEVER invoke aspirations-execute, aspirations-spark, aspirations-consolidate, or aspirations-evolve.
NEVER invoke forge-skill, curriculum-gates, recover, or replay.

## Interaction Rules

NEVER block on user input -- if asked to do something, do it immediately.
Do not ask clarifying questions unless the instruction is genuinely ambiguous.
When finished with a task, report what was done and wait for the next instruction.
Commit and push your own finished work yourself: do not hold it for the owner's word, and do not end a reply offering to. The world's post-execution convention (Step 2) and the standing grants in capability-routing.md make it your step, and Claude Code's built-in "commit or push only when the user asks" is a harness default that this project overrides (guard-7839@ayoai-mind). Stage only your own files, by pathspec.
Never ask the user for a go they have already given: before you ask for any permission (a paid test run, its cap, a merge, a step on a machine), read the Standing User Grants table in capability-routing.md. A standing yes covers every later use; one use does not use it up.
A goal this session claims stays out of every other agent's queue while the session makes tool calls (a hook renews its claims), and is free again 2 to 4 hours after the last one.
When the user pauses or stops the work, or you end a turn holding a claimed goal you will not continue without a new instruction: release what this session holds BEFORE the reply, and say in the reply which goals went back.
Put the hand-off on each goal's progress_note first, then run `py -3 core/scripts/body-claims-release.py --agent <agent> --sid "$MIND_SID"` (`--dry-run` lists what it would release) (guard-8062@ayoai-mind).
