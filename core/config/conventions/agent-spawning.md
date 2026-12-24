# Agent Spawning Convention

When spawning background or team agents, the host MUST inject primed context
directly into the agent's prompt using `build-agent-context.sh`. Spawned agents
receive context as data — they do NOT invoke `/prime` or any other skill.

## Script API

| Script | Purpose | Stdin |
|--------|---------|-------|
| `build-agent-context.sh --category <cat>` | Build context block for agent prompt | — |
| `build-agent-context.sh --category <cat> --repo <path>` | Include repo CLAUDE.md safety context | — |
| `build-agent-context.sh --category <cat> --role executor` | Include operation-tagged guardrails | — |
| `build-agent-context.sh --category <cat> --max-tokens <N>` | Limit output size (default 4000) | — |

**Arguments:**

| Argument | Required | Default | Purpose |
|----------|----------|---------|---------|
| `--category <cat>` | Yes | — | Target category for filtering. Comma-separated for multi-category. |
| `--repo <path>` | No | — | Path to target repo. Reads `<repo>/CLAUDE.md` for safety tier, test commands. |
| `--role <role>` | No | `researcher` | `researcher` = read-only. `executor` = can write/commit/push. |
| `--max-tokens <N>` | No | `4000` | Approximate output token budget. Truncates least-important sections first. |

**Output:** Plain text to stdout. Self-contained context block with section headers.
Read-only — no retrieval counter increments, no state file modifications.

**Output sections (in order):**

1. `AGENT CONTEXT` header — role, category
2. `── IDENTITY ──` — first lines of `agents/<agent>/self.md`
3. `── PROGRAM ──` — first lines of `world/program.md`
4. `── RESOLVED PATHS ──` — PROJECT_ROOT, WORLD_DIR, META_DIR, AGENT_DIR (always rendered, never truncated). Sub-agents grepping JSONL stores or tree nodes MUST use these resolved paths rather than searching only the local repo.
5. `── SEARCHING THE KNOWLEDGE BASE ──` — three fixed lines on searching the knowledge base (g-115-12591); both roles, never truncated
6. `── WHO CLAIMS, VERIFIES AND CLOSES ──` — the rule's three fixed lines (g-115-12593); both roles, never truncated; see § Who Claims, Verifies and Closes
7. `── REPO: <name> ──` — conditional on `--repo`; safety tier + test command + first 20 meaningful lines of the repo's CLAUDE.md
8. `── CONSTRAINTS (N guardrails) ──` — category-matched guardrails (+ operation-tagged guardrails for executor role)
9. `── LESSONS (N from reasoning bank) ──` — category-matched reasoning-bank entries
10. `── KNOWLEDGE (N nodes) ──` — category-matched knowledge-tree nodes by confidence desc

## Required Brief Elements (enforced by `agent-spawn-check`)

The `PreToolUse[Agent|Task]` hook `core/scripts/agent-spawn-check.sh`
(g-115-12588) enforces the brief contract at spawn time. A **fresh** brief
(no fork line) MUST carry ALL THREE:

1. **Role line** — exactly the line the context builder prints:
   `Role: researcher (READ-ONLY — ...)` or `Role: executor (Can write/commit/push — ...)`.
2. **Deliverables list** — a line starting `Deliverables:` followed, within
   10 lines, by at least one FILE or RECORD name (a path with a directory
   component or extension, or a record id like `g-115-12588`,
   `msg-20261016-221918-alpha-477`, `guard-323@ayoai-mind`).
3. **Primer** — the builder's `AGENT CONTEXT` block: run
   `bash core/scripts/build-agent-context.sh --category <cat> --role <role>`
   and paste its output into the brief. (The builder's output contains the
   role line inside the block, so the primer satisfies element 1 too.)

A **fork** brief instead OPENS WITH the literal line:

```
You are not the parent; do only this; write only these files.
```

and then still carries elements 1 and 2 (the primer is waived — a fork
inherits the parent's conversation).

A **tool-restricted** brief (`subagent_type: web-fetch`, g-306-795) carries
element 2 only. The harness gives that type no tool that can read or write
this repo, so the role line and the primer have nothing to govern:

```
Deliverables: a summary of <URL>, returned as your final reply
```

The list is `TOOL_RESTRICTED_TYPES` in the hook, and the test for joining it
is the tool set, never the name. A project- or user-level agent definition
that reuses the name gets no waiver: the hook reads every file under the
project's `.claude/agents`, the config dir's `agents` and `~/.claude/agents`,
and a file that declares the name, a folder there reached through a link, or
anything it cannot read means the full contract, with a line in the refusal
that says so. It cannot see a definition that reaches the harness another way
(a session flag, a plugin).

A refusal names the missing element(s)
and the builder command that fixes them. A genuinely unprimed throwaway
spawn may bypass with a written justification:
`AGENT_SPAWN_CHECK_OVERRIDE="<why>"` — logged to the gate-firings telemetry
(`agent-spawn-check`, decision=override). The hook fails open on its own
error.

The spawn pattern below MUST therefore include a `Deliverables:` line in the
prompt; omitting it is a refusal, not a style preference.

**Promotion note (g-115-12588):** this hook registers a NEW hook definition
in `settings.json` (`PreToolUse` matchers `Agent`/`Task`/`task` →
`core/scripts/agent-spawn-check.sh`). A live session takes a hook-definition
change at its next tool call on current builds (`promotion-runbook.md` Phase 6
step 2; rb-9625@ayoai-mind), so the live-plant default applies; the residents-restart
fallback (USER-executed) is only for a harness build that predates the
settings refresh.

## Mandatory Spawning Pattern

All agent spawning MUST follow this 3-step pattern:

```
# 1. Build context (host-side, before spawning)
Bash: agent_context=$(build-agent-context.sh --category "{cat}" [--repo "{path}"] --role {role})

# 2. Register agent (crash-safe: before dispatch so staleness timeout cleans up if dispatch fails)
Bash: pending-agents.sh register --id "{id}" --team "{team}" --goal "{goal_id}" --purpose "{desc}" --timeout 10

# 3. Spawn with context as prompt data
Agent(team_name="{team}", name="{id}",
      prompt="{agent_context}

              YOUR TASK:
              {task_description}

              TIME LIMIT: You have a maximum of 10 minutes. Wrap up and
              report your findings before then — do not start new work
              after 8 minutes of elapsed time.

              CONSTRAINTS:
              {role-specific constraints}",
      run_in_background=true)
```

**After the launch, the registration outlives the call.** Step 3 returns `{status: async_launched}` at once (`run_in_background=true`, and always from a REPL script), so the delegate is still running when the call returns. Wait with `Poll` for its task-notification, and run `pending-agents.sh deregister --id "{id}"` only in the turn that receives it, then verify every claimed write from its own store (guard-6737@ayoai-mind). A deregister in the script that launched the agent leaves the stop hook (Gate 2.5) with no tracked agent while the delegate works (rb-101923@ayoai-mind; the same agent repeated it on 2026-11-26, so the rule sits here, at the call-site).

## Role Constraints

### Researcher (default)
- READ-ONLY: Cannot write files, invoke skills, or call state-mutating scripts.
  For Mind stores this is ENFORCED, not advisory (g-115-12589; see the
  section below): a researcher subagent's call to any guarded Mind-store
  writer is refused (exit 3) with a message naming this rule.
- Receives category-filtered guardrails and reasoning bank entries
- Does NOT receive operation-tagged guardrails (commit, push, etc.)
- Reports findings via structured summary message

### Executor
- Can write, commit, and push
- Its shell MUST set `MIND_SUBAGENT_ROLE=executor` (export it at the start
  of the shell, or prefix it on each guarded command) before any Mind-store
  writer call, or the call is refused — the marker is the opt-INTO that
  overrides the default-researcher least-privilege rule (section below).
- Receives category-filtered guardrails PLUS all operation-tagged guardrails
  (tags: `commit`, `push`, `git`, `ci-cd`, `deployment`, `staging`)
- When `--repo` is provided and safety tier >= 4: receives explicit
  "Do NOT add CI/CD workflows" constraint
- MUST receive `--repo` when working on a specific external repo

## Who Claims, Verifies and Closes (g-115-12593)

The parent keeps the claim, the verification and the close. A subagent never
claims, closes or marks a goal complete, and never posts to the board. Its
report is a claim, not a write receipt (guard-7624@ayoai-mind): before the parent uses a
figure, a write or a verdict from it, the parent re-derives that from the
stores through their own read paths, because the delegate's own writes (its
note, its post, its report) are one source, not corroboration (guard-6737@ayoai-mind).
The parent makes the report checkable by briefing the durable home of every
artifact (guard-7561@ayoai-mind) and a script for every figure (rb-12871@ayoai-mind).

The primer prints the rule for both roles in four lines. Their one source is
`SPAWN_RULE_LINES` in `core/scripts/build-agent-context.py`; this section
quotes them verbatim, and `core/scripts/tests/test_spawn_rule_lines.py` pins
the primer for both roles and this quote, so a reword lands in one place:

```
── WHO CLAIMS, VERIFIES AND CLOSES ──
1. Your parent keeps the claim, the verification and the close: never claim, close or mark a goal complete, and never post to the board.
2. Your report is a claim, not a write receipt: your parent re-derives what it uses from the stores before relying on it, and your own writes are one source, not corroboration (guard-7624@ayoai-mind, guard-6737@ayoai-mind).
3. Make it checkable: name the durable home of every artifact and the command that printed every figure, and say what you did not check (guard-7561@ayoai-mind, rb-12871@ayoai-mind).
4. Do not stop, kill or signal any process; if one looks stale, report it instead (guard-7937@ayoai-mind).
```

**Worked example** — `msg-20261015-094548-bravo-155` (coordination board,
2026-10-15: the loop's completion of g-115-12574, run "in two delegated
stages that bravo verified"). What it says about the delegate claims it
re-derived and corrected:

> OUTCOME 4: MET — my own Phase 5 re-derivation of the delegate's claims

> CORRECTIONS TO DELEGATE REPORTS. (1) The stage-1 report called the staging clone's latest tag v2.12.93: that is its stale local main; staging carried tags through v2.12.100 and was 12 commits behind origin (freshness SAFE).

> (2) The stage-2 report read "All clean ... 0 new regressions" and omitted the degraded Phase 5 item 8 environment (OUTCOME 5); its "21 dest-only ids" is 20 by my recount, none new by id.

and the one delegate claim it left unverified, labelled as such:

> the delegate reports the staging world is not a configured peer on this box (peer-board-post exit 3, not re-run by me)

**The executable procedures live elsewhere**; this section is the rule and its
text and writes no second procedure: g-115-11686 (a forged skill for delegation
to a fresh-context subagent with store read-back), g-115-12400 (the verify
bundle for a delegated reflect pass) and g-115-12036 (the reducer-side read-back
of a delegated skill run, the mechanical half of the verification).

## Mind-store Write Guard (role enforcement, g-115-12589)

Read-only is no longer advisory for Mind stores: the ten canonical writer
entries (board-post, aspirations-claim, aspirations-release,
aspirations-add-goal, aspirations-update-goal, goal-field-append,
reasoning-bank-add, reasoning-bank-update-field, guardrails-add,
guardrails-update-field) call the shared guard
`core/scripts/subagent-write-guard.sh` at entry and REFUSE (exit 3) a call
from a subagent context whose role is researcher — explicit or default.
Census of every writer (guarded / delegator / deliberate exception):
`core/config/conventions/subagent-write-census.md`.

**The identification decision (recorded for OUTCOME 2 of g-115-12589).** The
spike (evidence: `agents/alpha/sessions/7bdb1a3727554887be852accd7eb5418/scratch/g12589-spike-evidence.md`)
measured the options the goal named and rejected both:

- **Payload field: none exists.** The raw PreToolUse hook payload carried no
  field distinguishing a subagent's tool call from its parent's (measured on
  zakcode: 4 parent calls captured, 0 subagent calls — the subagent ran as a
  separate session id with zero hook rows and zero hook fields).
- **Parent-side register: not needed.** A register would be shared state and
  would require the two-overlapping-spawns test; the per-process predicate
  below has NO shared state, so parallel and background spawns are
  independent by construction — each subagent is classified from its OWN
  process env, and the only shared artifact is the append-only audit log.
  (The register's measured two-overlapping-spawns test therefore does not
  apply: there is no register.)

**The mechanism chosen: a two-layer process-env predicate**
(`core/scripts/subagent-write-guard.py`):

- **Layer 1 — the spawner's role marker** (primary, harness-independent):
  `MIND_SUBAGENT_ROLE=researcher|executor`. Least privilege: a subagent
  context WITHOUT the marker is a RESEARCHER — the spawner opts a subagent
  INTO write access, never opts it out. The marker travels as a prompt-level
  constraint (below), because the harness `Agent()` tool gives the host no
  way to set a subagent's process env; the subagent's own shell sets it.
- **Layer 2 — the drift catch:** a process in a harness session (marker
  `ZAKCODE_SESSION` on zakcode boxes; `CLAUDECODE` on Claude Code boxes)
  that LACKS `MIND_SID` — the stamp the parent-side PreToolUse hook
  (`bash-agent-inject.py`) injects unconditionally onto every parent Bash
  call (guard-341@ayoai-mind / rb-386@ayoai-mind) — is an unmarked writer: refused as default
  researcher. Non-harness processes (daemons, cron, human terminals) are
  allowed by design: the guard must never wedge the fleet's maintenance.
  (`MIND_AGENT` is deliberately NOT a marker — it leaks into non-hook
  contexts and would false-allow a drift case.)

**Limits — must be stated wherever this is cited:**

1. **DRIFT GUARD, NOT A SECURITY BOUNDARY.** Both layers read process env,
   which a subagent can set itself (`export MIND_SID=...` passes layer 2;
   the layer-1 marker is self-asserted from the prompt). The guard stops a
   WELL-INTENTIONED subagent from ACCIDENTALLY writing to Mind stores while
   continuing its parent's plan — the measured defect this goal was filed
   for. It must not be cited as protection against a deliberate or
   adversarial subagent.
2. **Cross-harness (measured on both).** On zakcode builds before its
   ADR-0367 the PreToolUse hook does NOT fire for subagent tool calls, so
   layer 2 sees subagent calls unmarked. From ADR-0367 on it fires there
   too, with the parent's session id and the subagent's `agent_id`;
   bash-agent-inject exports that as `MIND_SUBAGENT_ID`, which layer 2
   reads as a subagent under `ZAKCODE_SESSION`, so the zakcode verdict is
   unchanged (g-115-14212). On a Claude Code box the hook fires for subagent calls
   too (MEASURED 2026-10-19, Claude Code 2.1.287, g-115-12750: an
   Explore subagent's Bash call carried MIND_SID and CLAUDECODE and no
   MIND_SUBAGENT_ROLE, identical to the parent's own call), so layer 2
   reads such a call as marked and ALLOWS it. Layer 2 therefore has no
   subagent arm on Claude Code, and a subagent that omits the role marker
   is NOT refused there: the default-researcher rule above holds on
   zakcode only, and layer 1 can refuse only when the subagent's own shell
   exports the marker (the researcher role line below does not instruct
   that; g-115-12822 owns the decision).
3. **Background and parallel subagents:** no special limit — the predicate
   is per-process, so overlapping spawns cannot interfere.
4. **Fail-open.** Any error in the identification (or the audit write)
   ALLOWS the call, with a stderr warning and an audit line
   (`core/logs/subagent-write-guard-audit.jsonl`). A guard that can wedge
   the fleet's writers is worse than no guard.
5. **Audited override.** `MIND_WRITE_OVERRIDE=<reason>` allows one call and
   logs the reason — the operator's escape hatch for a genuine false
   positive, not a routine path.
6. **Hook-launched calls must mark themselves (g-115-12750).** A hook
   subprocess carries `CLAUDECODE` and `CLAUDE_PROJECT_DIR` but never
   `MIND_SID` (measured on a Claude Code box: 2,181 hook launchers across
   five hook events, none marked; `stop-hook.sh` Gate 2.5 states it for the Stop
   hook), so layer 2 classifies an unmarked hook-launched call to a guarded
   entry as a subagent and refuses it — silently where the hook discards the
   exit code. Each such call site carries `MIND_SID=<the hook's session id>`
   on the call itself, never a global export. The sites, the evidence and the
   not-measured items (the Stop hook directly; any Zak-Code box) are in
   `subagent-write-census.md` § HOOK-LAUNCHED CALLS and pinned by
   `core/scripts/tests/test_hook_launched_writer_marks.py`. A NEW hook-launched
   caller of a guarded entry must add its own mark.
7. **A pytest run is not a subagent, and a missing guard script fails open
   (g-115-12750).** The suite's conftests scrub `MIND_SID` and leave the
   harness marker, so layer 2 read every wrapper a test launched on a harness
   box as an unmarked writer. `identify()` therefore returns `non-harness`
   while `PYTEST_CURRENT_TEST` is set. That exempts layer 2 only: a layer-1
   `MIND_SUBAGENT_ROLE=researcher` still refuses under pytest. Each wrapper's
   guard line also skips the call when `subagent-write-guard.sh` is absent (a
   sandbox copy, a half-promoted tree), the same fail-open posture as limit 4.
   Detail and the scoped-run numbers: `subagent-write-census.md` § TEST-SUITE
   COLLISIONS.

**The spawn pattern's role line.** The CONSTRAINTS block of every spawn
MUST carry the role line:

- Researcher (default — may be omitted): `ROLE: researcher (READ-ONLY).
  Mind-store writers (board posts, claims, goal writes, lesson writes) will
  REFUSE your calls (exit 3) — report findings via your summary instead.`
- Executor: `ROLE: executor. Your shell MUST set
  MIND_SUBAGENT_ROLE=executor (export it at the start of the shell, or
  prefix it on each guarded command) before any Mind-store writer call, or
  the call is refused (exit 3).`

## When `--repo` is Required

- Any goal that creates, modifies, or deletes files in an external repo
- Any goal involving commit, push, CI/CD, or deployment
- NOT required for pure knowledge/research tasks or framework-only work

## Anti-Patterns

- **NEVER** include `"invoke /prime"` or `"First, invoke /prime"` in agent prompts.
  `/prime` is a heavyweight multi-phase protocol designed for the host agent's
  full session context window, not for sub-agents.
- **NEVER** spawn executor agents without `--repo` when the task targets a specific repo.
  The CI-on-Tier-4 incident happened because the agent had zero repo context.
- **NEVER** spawn agents without context. Bare `Agent()` calls without
  `build-agent-context.sh` start with zero domain knowledge and zero guardrails.
- **NEVER** use generic prompts like "fix and push" or "ship changes."
  Always include repo constraints and role-specific guardrails.
- **NEVER** treat the Mind-store write guard as a security boundary — it is
  a convention/drift guard (both layers read spoofable process env). Cite it
  for accidental-drift prevention only.
- **NEVER** export `MIND_SUBAGENT_ROLE` in the HOST's own environment. The
  marker belongs to the subagent's prompt constraints, set by the subagent's
  own shell; a researcher marker in the parent's env would make the PARENT'S
  own writer calls refuse (layer 1 fires in any harness context).
- **NEVER** spawn an executor without the role-marker constraint line — an
  executor that forgets `MIND_SUBAGENT_ROLE=executor` is refused on its
  first writer call (least privilege by design; fix the spawn, don't raise
  the override).

## Token Budget Guidance

| Role | Recommended Budget | Rationale |
|------|-------------------|-----------|
| Researcher | 3000 | Orientation context, room for research findings |
| Executor | 4000 (default) | Needs full constraints + repo context |
| Multi-category | 5000 | Multiple domains increase context needs |

Truncation priority (least-important cut first):
1. Knowledge tree nodes (cut from bottom)
2. Reasoning bank entries (cut from bottom)
3. Guardrails (never cut — safety-critical)
4. Repo context (never cut — safety-critical)
5. Identity and Program (never cut)
