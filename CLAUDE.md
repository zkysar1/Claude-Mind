# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Purpose

Domain-agnostic continual learning base agent. Forms hypotheses, tracks outcomes, builds memory, and self-evolves reasoning. Reusable foundation for any domain needing autonomous learning, reflection, and improvement.

## Architecture

**Claude-native data repository** — no source code or build tools. State lives in YAML, JSONL, and Markdown files that Claude reads, reasons over, and updates autonomously.

### Framework vs State Split (4-Tier Architecture)

- **`core/`** — Framework (agent-editable, git-audited): config definitions (`core/config/`, including `conventions/` reference files), scripts (`core/scripts/` — all JSONL stores accessed exclusively via these).
- **`meta/`** — Agent-editable meta-strategies, domain-agnostic. External path via `agents/<agent>/local-paths.conf`.
- **`world/`** — Collective domain state shared across agents. External path via `local-paths.conf`. Contains knowledge tree, aspirations, pipeline, reasoning bank, guardrails, board, conventions, `program.md`.
- **`agents/<agent>/`** — Per-agent private state: session, journal, experience, `self.md`, curriculum. Parent dir configurable via `AGENTS_PARENT_DIR` (see Agent-dir Resolution).

**External paths**: `world/` and `meta/` paths configured per-agent in `agents/<agent>/local-paths.conf` (gitignored). See `core/config/conventions/external-paths.md`.

Full project structure tree, Core Systems file-location table: `core/config/architecture-reference.md`.

### Core Design Principle: No Terminal State

Perpetual loop. Completion seeds the next cycle. `/aspirations loop` is the heartbeat — it never exits. *(Full rules in `core/config/modes/autonomous.md`)*

### Core Design Principle: Consolidate Before Expand

Depth over breadth. An aspiration 90% complete pulls harder than a new one. New directions require >25% average completion or explicit justification.
*(Full rules in `.claude/rules/consolidate-before-expand.md`)*

### Mode System

Three operational modes. Mode is the single user-facing control — state and persona derived automatically.

| Mode | State | Persona | Capabilities |
|------|-------|---------|-------------|
| `reader` (safe floor) | IDLE | ON (light) | Read knowledge, prime, answer questions. No writes. Opt-in via `/stop <agent-name> --reader`. |
| `assistant` (post-stop default) | IDLE | ON (full) | Reader + write to tree, remember things, research when asked, accept directives. No loop. |
| `autonomous` | RUNNING | ON (full) | Everything. Self-directed perpetual learning loop. |

Agent name REQUIRED on `/stop` — bare `/stop` is refused. Disk default (absence of `agent-mode`) is reader.
Mode rules: `core/config/modes/{mode}.md` (loaded on demand). Signal file: `agents/<agent>/session/agent-mode`.
Scripts: `session-mode-get.sh`, `session-mode-set.sh` (only /start and /stop may write).

### Cognitive Primitives

A goal is for work that would otherwise be lost. A goal's steps (read, fixes, merge, check) are done in it, not filed. One event: one goal at most. `HIGH` means needed now: somebody outside the fleet is being hurt, money, security or data is at risk, the owner asked for it, or work in flight cannot finish without it. The fleet's own tools: only when they have stopped work. The rest is parked. Titles: Unblock (CREATE_BLOCKER), Investigate, Idea, Maintain (fix made, `completed`). More: `core/config/cognitive-primitives-digest.md`.

## Agent-dir Resolution

**Rule**: Never write `PROJECT_ROOT / agent_name` or `$PROJECT_ROOT/$AGENT` directly. Use `agent_dir(name)` or `$(agent_dir "$AGENT")` instead. For per-session paths use `agent_session_dir(name, sid)`.

Helper API (`_paths.sh` / `_paths.py`): `agents_root()`, `agent_dir(name)`, `agent_sessions_root(name)`, `agent_session_dir(name, sid)`, `agent_state_dir(name)`, `enumerate_agent_confs()`, `is_under_agent_dir(p)`.

**Read `core/config/conventions/agent-dir-resolution.md` BEFORE changing `AGENTS_PARENT_DIR`/`SESSIONS_DIRNAME`/`SESSION_DIRNAME` or adding any glob that sweeps agent dirs** — sync-site tables, cross-agent glob consumer table, audit greps.

## Session Binding (Phase 2.6)

Binding lives at `agents/<name>/sessions/<SID>/binding.yaml` (legacy `.active-agent-<SID>` is migration fallback). Resolver: `session-binding-read.sh <SID>`. Writer: `session-binding-write.sh` (called by /start with `--retire-legacy`).

Two-tier layout: `agents/<name>/sessions/<SID>/` (per-session state) vs `agents/<name>/session/` (singular, cross-session state: `agent-state`, `agent-mode`, `handoff.yaml`, etc.). Detail: `core/config/conventions/session-state.md` "Two-Tier Session Layout".

## Convention Index

Schema, script API, or protocol details for any subsystem live in `core/config/conventions/` (`load-conventions.sh <name>`); `retrieve.sh --include-framework` also returns them. The file-by-topic table is `core/config/convention-index.md` (loaded on demand). Read `agent-dir-resolution.md` BEFORE changing `AGENTS_PARENT_DIR`/`SESSIONS_DIRNAME`/`SESSION_DIRNAME` or adding an agent-dir glob. **This world is not alone**: peer deployments, `cross-deployment-channel.md`. Always-loaded prose may not grow: `hot-path-size-budget.md`. Credentials: `secrets.md` (read them with `env-read.sh`).

## Universal Conventions

### File Formats
YAML for config/indexes. JSONL for lifecycle records (aspirations, pipeline, experiences, reasoning bank, guardrails, journal). JSON for metadata. Markdown + YAML front matter for knowledge articles and journal entries.

### Domain-Free Cognitive Core
`world/` = shared domain state. `<agent>/` = per-agent private state. `meta/` = domain-agnostic strategies. `core/` + `.claude/` = framework (describes intent, never domain-specific implementation). Domain knowledge lives in `world/` (conventions, guardrails, reasoning bank, tree, forged skills). Agent state lives in `<agent>/` (experience, journal, session).

### Naming Rules
- All filenames: **lowercase, kebab-case** (hyphens, no spaces, no underscores except pipeline/experience record IDs)
- ISO 8601 dates everywhere. Timestamps: naive UTC via `$(date +%Y-%m-%dT%H:%M:%S)`, enforced by `.claude/settings.json` env `TZ=UTC`. After changing TZ posture, restart daemons. Why: `core/config/architecture-reference.md` § Timestamp Posture.

### ID Formats
- Aspirations: `asp-NNN` | Goals: `g-NNN-NN` | Prep tasks: `pt-NNN` | Guardrails: `guard-NNN` | Reasoning bank: `rb-NNN` | Beliefs: `bel-NNN` | Transitions: `trans-NNN` | Spark questions: `sq-NNN` (candidates: `sq-cNN`) | Pattern signatures: `sig-NNN` | Strategy archive: `sa-NNN` | Experiences: `exp-{source-id-or-slug}` | Pipeline: `YYYY-MM-DD_slug`
- Agent-queue goal ids repeat across agents: always say whose (g-115-8567)

### Priority Values
- `HIGH`, `MEDIUM`, `LOW` (uppercase)

### Status Values

Goals: `pending`, `in-progress`, `completed`, `blocked`, `skipped`, `expired`, `decomposed`, `superseded` | Pipeline: `discovered`, `active`, `resolved`, `archived` | Aspirations: `active`, `completed`, `paused`, `retired`. Full per-entity status lists: see convention files.

### Pipeline Rules
- **Never delete** pipeline records — move via `pipeline-move.sh`
- Journal entries are **append-only**
- Hypothesis horizons: `micro`, `session`, `short`, `long`
- Hypothesis types: `high-conviction`, `calibration`, `exploration`, `contrarian`

### Python Invocation (Windows)
`python3` hits a Microsoft Store stub (exit 49). **Rule**: use `bash core/scripts/<wrapper>.sh` or `py -3 -c "..."` for direct Python. Use `python3` only inside `.sh` scripts that source `_paths.sh`. Detail: `core/config/conventions/python-invocation.md`.

### Daemon-Only Architecture
Daemon-backed wrappers have no Python CLI fallback, and new endpoints are daemon-only from day 1. See `.claude/rules/no-python-cli-fallback.md`.

### Self File Format and The Program
Shared purpose: `world/program.md`. Agent identity: `agents/<agent>/self.md` (YAML front matter + markdown body). Schema: `.claude/rules/self.md`.

### Skill Invocation Rules
- **Control skills** (/start, /stop, /open-questions): user-only. Their `disable-model-invocation: true` front matter makes the harness refuse a call from Claude.
- **Hybrid skills** (/agent-completion-report, /backlog-report, /encode-session, /forge-skill, /priority-review, /sprint-planning, /verify-learning, /generate-domain-goals, /update-framework): user AND agent
- **Internal skills** (`user-invocable: false`): agent-only during RUNNING
- **No blocking on user input in RUNNING state**

### Testing
Run the tests after a code change, and do not call it done until they pass. In this repo, `bash core/scripts/run-scoped-suite.sh` runs the tests that reference your uncommitted changes and exits 0 pass, 1 fail, 2 inconclusive (an empty selection is not a pass). `bash core/scripts/run-full-suite.sh` runs all three testpaths and is long-running: use it when the scoped run is inconclusive, when the change touches `pytest.ini`, a `conftest.py`, `_paths.*` or the storage backend, and before a release. Both pin `STORAGE_BACKEND=local` and skip the `daemon_integration` tests, which can take over a live daemon; run a test file directly only with `STORAGE_BACKEND=local` set. In a product repo, use the test command in that repo's own CLAUDE.md. Which tier a closure owes: `.claude/rules/run-full-suite-after-deep-code.md`.

### Tool Usage + Write Permissions

- Use `Write` only for NEW files. Use `Edit` for existing files.
- All JSONL stores accessed exclusively via scripts. See convention files for APIs.
- Working memory (`agents/<agent>/session/working-memory.yaml`) accessed exclusively via `wm-*.sh` scripts. See `core/config/conventions/working-memory.md`.
- Never write platform auto-memory: it is off here (`autoMemoryEnabled: false` and an Edit deny in `.claude/settings.local.json`). When the user says "remember", write to the knowledge tree; which store each kind of learning goes to: `core/config/conventions/learning-routing.md`.

| Path | Permission | Purpose |
|------|-----------|---------|
| `world/**` | Create, write, edit, delete | Collective domain state |
| `<agent>/**` | Create, write, edit, delete | Per-agent private state |
| `meta/**`          | Create, write, edit    | Agent-editable meta-strategies    |
| `.claude/skills/**`, `.claude/rules/**`, `core/scripts/**`, `core/config/**`, `CLAUDE.md`, `.claude/settings.json` | Create, write, edit | **Framework — agent-editable, git-audited.** Git-tracked + loop-committed. `settings.json` gated by fail-closed `settings-structural-validator`. Be surgical (`implementation-discipline.md`). |
| `.claude/settings.local.json`, `core/scripts/settings-structural-validator.{py,sh}` | **CONSTITUTIONAL ANCHOR — agent MUST NOT edit** | Keystone making everything else safely editable. Changes need a user-authorized maintenance path, never autonomous. Detail: `core/config/conventions/constitutional-rings.md`, rb-931. |

**The two-file settings rule**: `.claude/settings.json` = **agent-editable** (hooks, env, permissions). `.claude/settings.local.json` = **agent-MUST-NOT-edit** constitutional anchor. Do NOT user-gate framework patches to `.claude/skills/**`, `.claude/rules/**`, `core/**`, or `CLAUDE.md` — the agent applies these itself; user-gating is a capability-routing violation (see `.claude/rules/capability-before-user.md`).

**Framework changes start at the dev source** and reach staging, then production, only by the promotion train, one stage at a time: never edit framework files or file framework work there directly, and file no one-off "promote X" goal. Infrastructure changes inside already-authorized accounts need no sign-off; new recurring spend, a new paid account or a billing impact gets a heads-up, never a block. Read `.claude/rules/promotion-cycle.md` before promoting.

**Mode-based capability gating**: Each skill has `minimum_mode` front matter (reader, assistant, autonomous). Skills check mode at entry and refuse if insufficient.

## Session Start Protocol

1. Bash: `session-state-get.sh` → read state
2. Branch on state (check state BEFORE loading mode — avoids contradictions):
   - **If NO_AGENT**: No agent bound. Suggest: `/start <agent-name>` to create/resume. DONE.
   - **If UNINITIALIZED**: Follow `.claude/rules/user-interaction.md` UNINITIALIZED protocol. DONE.
   - **If RUNNING**: If this is a new session (not an autocompact resume), suggest `/start <agent> --mode reader` or `--mode assistant`. DONE — do not invoke boot or auto-resume.
   - **If IDLE**: Bash: `session-mode-get.sh` → read mode (default: `reader`).
     **Interrupted-stop check**: Bash: `bash core/scripts/stop-checkpoint.sh resume-needed`.
       - Exit 0 + `mode == autonomous`: invoke `/aspirations-graceful-stop --resume`. DONE.
       - Exit 0 + `mode` is assistant/reader: `bash core/scripts/stop-checkpoint.sh clear`, then continue below.
       - Exit 1 (common case): continue below.
     Read `core/config/modes/{mode}.md`. Invoke `/prime`, then ready for user.

### Agent-Session Binding

`MIND_AGENT` env var is the ONLY agent resolution mechanism. The PreToolUse[Bash] hook (`bash-agent-inject.sh`) auto-injects it from the Session Binding above. Override: `MIND_AGENT=<other> <cmd>`. Multiple terminals work independently.

## Knowledge Retrieval (All States)

When persona is active, consult knowledge before answering domain questions (`core/config/conventions/retrieval-escalation.md`):
1. **Tier 1 — Knowledge Tree**: `retrieve.sh --category {category} --depth medium`
2. **Tier 2 — Codebase**: Grep/Glob/Read on the primary workspace
3. **Tier 2.5 — Peer Worlds**: `peer-retrieve.sh` — only `status: empty` at `completeness: complete` licenses a negative
4. **Tier 3 — Web Search**: WebSearch/WebFetch (assistant/autonomous only)

Stop at first sufficient tier. Never say "I don't have context" without attempting all eligible tiers.

## External Knowledge Hubs

Reference bundles for agent-cognition grounding (distinct from retrieval escalation). Clone and read when improving self, framework, or agent design.

| Hub | Source | Consult when |
|-----|--------|--------------|
| **Research-Analyst hub** | private; address and use: `world-cat.sh conventions/external-knowledge-hubs.md`. Agent design, perception, memory, planning, learning/adaptation | Improving self, framework, or agent design |

Registered at dev source; flows downstream via promotion (why: `core/config/architecture-reference.md`).

## User Control Commands

| Command | Effect | Valid From |
|---------|--------|-----------|
| `/start <name>` | Create/resume agent in autonomous mode (default) | UNINITIALIZED, IDLE |
| `/start <name> --mode reader` | Reader mode (read-only) | UNINITIALIZED, IDLE, RUNNING* |
| `/start <name> --mode assistant` | Assistant mode (user-directed) | UNINITIALIZED, IDLE, RUNNING* |
| `/stop <agent-name> [--reader]` | Consolidate → drop to assistant (or reader with `--reader`) → IDLE. Agent name REQUIRED — bare `/stop` is refused. | RUNNING, IDLE |
| `/verify-learning` | Post-test verification | ANY |
| `/open-questions` | Show open questions | ANY |
| `/agent-completion-report` | Show what changed *(agent-callable)* | ANY |
| `/backlog-report` | Sprint planning backlog *(agent-callable)* | ANY |
| `/priority-review` | Priority dashboard *(agent-callable)* | ANY |
| `/sprint-planning` | Sprint-planning pass: backlog, directives, hygiene, verified writes. `--ultra` = multi-agent *(agent-callable)* | ANY (assistant+) |
| `/encode-session` | 7-lane learning pass on current chat: tree/rb/guardrails/experience encoding, Maintain goals, blocker re-probe *(agent-callable)* | IDLE (assistant) |
| `/generate-domain-goals` | Supply-side goal generation: six-lens recon, evidence-backed candidates, adversarial verification, dedup filing. `--ultra` = multi-agent *(agent-callable)* | ANY (assistant+) |
| `/update-framework` | Pull newest framework release from staging Mind via `pull-promotion.md`. Never web-search *(agent-callable — recurring g-002-02)* | ANY (assistant+) |

\*RUNNING + reader/assistant = **observer session** (coexists with autonomous loop, no state writes). See `core/config/conventions/session-state.md`.

### Enforcement Rules

1. Claude MUST NOT invoke /start, /stop, or /open-questions.
2. Claude MUST NOT invoke boot or start the aspirations loop without RUNNING state and autonomous mode.
3. In reader mode: read-only assistant. May read state but MUST NOT execute write operations or workflow skills.
4. In assistant mode: user-directed assistant. May read and write when asked but MUST NOT self-initiate or run the loop.
5. In autonomous mode (RUNNING state): autonomous via aspirations loop.
6. Auto-resume after autocompact is handled by the stop hook (unconditional BLOCK + LOOP_CONTINUE), NOT by the Session Start Protocol. A new session that finds RUNNING state must show the error (or start an observer session if `--mode reader|assistant` is requested), not auto-resume.

### Autonomous Loop Rules

See `core/config/modes/autonomous.md` (loaded on demand in autonomous mode).

## Auto-Session Continuation

Signal files (`agents/<agent>/session/`): `agent-state`, `agent-mode`, `persona-active`, `stop-loop`, `stop-requested`, `handoff.yaml`, `runner-token`, etc. Full table, compact checkpoint, context dedup: `core/config/conventions/session-state.md`.

## Available Skills

The harness lists every skill, with its description, each turn. Internal skills (`user-invocable: false`) are agent-only, RUNNING state; hybrid skills are listed under Skill Invocation Rules; forged skills: `world/forged-skills.yaml`. Skill chaining map: `core/config/architecture-reference.md`.
