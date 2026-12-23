---
name: forge-skill
description: "Forges a new SKILL.md from a recurring capability gap recorded in meta/skill-gaps.yaml, registers it in world/forged-skills.yaml, creates companion scripts for restricted operations, announces on the message board, and adds a validation goal. Use whenever a gap reaches the forge threshold (times_encountered >= 2, estimated_value >= medium, no duplicate skill exists) and the curriculum permits forging, or the user runs /forge-skill list / skill {gap-id} / request {name}: {purpose} / check / dismiss {gap-id}. A user asking in chat or by directive for a new skill IS a request: run the request sub-command, never make them wait for a recurring gap. Wraps Anthropic's generic skill-authoring pattern (see anthropics/skills/skill-creator) with this agent's gap-detection, registry, and validation loop."
user-invocable: true
triggers:
  - "/forge-skill"
parameters:
  - name: sub-command
    description: "skill <gap-id> | request <name>: <purpose> | check | list | dismiss <gap-id>"
    required: true
execution_history:
  total_invocations: 0
  outcome_tracking:
    successful: 0
    unsuccessful: 0
    success_rate: 0.0
  last_invocation: null
  known_pitfalls: []
  reconsolidation_trigger: "After 10 invocations with declining success rate, trigger skill review"
conventions: [aspirations, tree-retrieval, board]
minimum_mode: assistant
revision_id: "skill-bootstrap-forge-skill-2a3db3"
previous_revision_id: null
---

# /forge-skill — Skill Forge

Meta-skill that creates new skills from recurring capability gaps tracked in
`meta/skill-gaps.yaml`. Forged skill SKILL.md files go in `.claude/skills/` for
Claude Code discovery. Metadata is tracked in `world/forged-skills.yaml` (not `_tree.yaml`).

## How Claude Code discovers skills (read first)

At startup the harness loads each skill's `name`+`description` into the system prompt — ALL
Claude knows until it fires — so the description is the ONLY signal that decides whether a
skill fires; a vague one silently undertriggers (see ## Writing Effective Descriptions).

## Prior art — Anthropic's `skill-creator`

Anthropic publishes a generic skill-authoring skill at
`anthropics/skills/skills/skill-creator/SKILL.md`
(https://github.com/anthropics/skills/blob/main/skills/skill-creator/SKILL.md)
and a normative best-practices doc at
https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices.

`/forge-skill` layers THIS agent's domain on top of that generic reference:

- Gap detection via `meta/skill-gaps.yaml` (encounter counts, value estimates)
- Curriculum and developmental gates (CALIBRATE+ / EXPLOIT+ thresholds)
- Companion-script generation for restricted operations (SSH, API scopes)
- Registration in `world/forged-skills.yaml` + git-commit of the skill body (fleet distribution)
- Message-board announcement and aspirations-loop validation goal

## Sub-commands

### Step 0: Load Conventions

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

### `/forge-skill list` — Show gaps and forged skills

1. Bash: skill-gap-index.sh --status registered; forge-gate-check.sh --all --json
2. Table of those gaps, then the counts its first line gives of the rest: | ID | Name | Encounters | Value | Status | Forge-eligible? |
   (yes if in `forge_ready`, else its `reasons`)
3. Bash: world-cat.sh forged-skills.yaml; list them with creation dates
4. Summary: `evaluated`, count of `forge_ready`

### `/forge-skill request <name>: <purpose>` — Forge a skill the USER asked for

A user asking for a skill — in chat, in a directive, or in a goal they filed — IS the
justification the recurring-gap gates below exist to approximate. Do NOT make the user
wait for `times_encountered` to climb, and NEVER bump an existing gap's counter to clear
the threshold: a gap's identity is its procedure (guard-3177) and a forced count is a
false record.

1. Bash: `load-conventions.sh aspirations` if not loaded.
2. Register the gap with the request as its evidence, through the same script the forge
   lanes use (it assigns the id, appends the whole element, retries once on a refusal and
   reads the gap back):
   ```
   Bash: echo '{"procedure_name":"<name>","description":"<purpose>","estimated_value":"high","type":"utility","times_encountered":<forge_threshold>,"requested_by":"user","encounter":{"date":"<YYYY-MM-DD>","context":"user request: <the user's words, verbatim>"},"reason":"user request"}' | bash core/scripts/skill-gap-record.sh
   ```
   `times_encountered` is set to `forge_threshold` because the request satisfies the
   threshold by definition; `requested_by: user` records WHY, so no auditor reads it as an
   organic count. Take gap-NNN from the printed `gap_id`, and act on the printed `verdict`
   as aspirations-spark's forge-awareness block says (registered: go on; unconfirmed: go
   on and say so; failed or refused: stop and report it).
3. Continue at `/forge-skill skill gap-NNN` below. For a `requested_by: user` gap the two
   AUTONOMOUS-readiness gates are WAIVED and the waiver is written into the Step 9 report:
   the curriculum contract (`allow_forge_skill`) and the category capability-level gate
   both measure whether the agent may forge ON ITS OWN, and a user request answers that.
   Every other step applies unchanged — overlap check, description check, Step 3.5 quality
   gate, Step 3.6 dogfood, registration, board, test goal. The user asked for a skill, not
   for a bad one.

### `/forge-skill skill <gap-id>` — Create a new skill from a gap

**Forge Criteria** (ALL must be met). `bash core/scripts/forge-gate-check.sh <gap-id>`
checks every one except the last, reads each threshold from its source (g-115-9042),
and prints ONE verdict line (PASS | BLOCK | WAIVED) naming every input:
- Status does not suppress forging (`core/config/skill-gaps.yaml` → `gap_statuses`).
- `times_encountered >= config.forge_threshold`; `estimated_value` (its leading word) `>= medium`.
- Curriculum contract `allow_forge_skill` permits forging (`curriculum-contract-check.sh`).
- Developmental gate, type-dependent: gap `type` (absent → `utility`, g-115-3131) selects
  `gap_types[type].forge_gate` — utility CALIBRATE, analytical EXPLOIT. With
  `--category <tree-node-key>` the related node's stored `capability_level` must reach it
  (guard-1195; scale `core/config/tree.yaml` `domain_health.competence_mapping`); without
  it, the agent's developmental-stage `tree_maturity` must.
- **User-requested gap** (`requested_by: user`, filed by `/forge-skill request`): verdict
  WAIVED — the curriculum contract and the developmental gate are waived; every other
  criterion still applies.
- No existing skill covers the same procedure (not scripted — checked at Step 1).
Rationale (the SSOT, the g-250-269 correction, the typeless default):
core/config/rationale/forge-skill-gates.md.

**Forge Process**:

1. **Validate** — `Bash: bash core/scripts/forge-gate-check.sh <gap-id>`, adding
   `--category <tree-node-key>` when the gap maps to a knowledge-tree category.
   Exit 1 (BLOCK): report its verdict line — it names each failing criterion — and abort.
   Exit 2: it could not evaluate; report the error and abort. Exit 0: confirm no existing
   skill covers the same procedure, then continue (on WAIVED, log `gate waived: user
   request` for the Step 9 report).

2. **Extract Procedure** — Read the gap's `encounter_log` contexts and the
   `related_skill` SKILL.md to identify the repeated manual steps. Summarize
   into a procedure template:
   - API endpoints used
   - Parameters that vary per invocation
   - Output format expected by the parent skill
   - Error handling patterns observed
   - Which Claude Code tools (Bash, Write, WebFetch, etc.) the procedure requires
   - Map API endpoints to WebFetch calls
   - Map data processing steps to Bash commands (if applicable)
   - Map file creation to Write (within <agent>/ or .claude/skills/ for forged skills)
   - **Companion scripts**: If the procedure involves restricted or deterministic
     data access (SSH, API calls with read-only enforcement), create companion
     shell scripts in `world/scripts/` (resolved as `$WORLD_DIR/scripts/`):
     - Scripts enforce access boundaries the LLM cannot bypass (e.g., read-only
       SSH commands, download-only SCP, specific API scopes)
     - Scripts use `core/scripts/env-read.sh` for all credentials — no hardcoded secrets
     - Scripts consume credentials in the same shell invocation (variable, not disk)
     - The forged SKILL.md MUST reference companion scripts for restricted
       operations and MUST say "MUST use companion scripts, never raw [tool]"
     - Script naming: `{resource}-{verb}.sh` (e.g., `data-list.sh`, `data-download.sh`)
     - Placement fork (framework/domain split, g-115-1982): scripts that touch
       DOMAIN resources (named services, product APIs, SSH targets) go in `world/scripts/`
       (`mkdir -p "$WORLD_DIR/scripts/"`, shared across agents); pure FRAMEWORK helpers
       (domain-free per `domain-leak-check.sh`) go in `core/scripts/`. Precedent: `backend-cat.sh`.
     - PID files live alongside scripts in `world/scripts/` (single-writer, `kill -0` liveness checks)
     - Mark scripts executable: `chmod +x "$WORLD_DIR/scripts/"*.sh`

3. **Create SKILL.md** — Write new skill file:
   ```
   .claude/skills/{new-skill-name}/SKILL.md
   ```

   PLACEMENT CHECK: if the procedure references domain-specific infrastructure (services,
   product APIs, account IDs, hostnames), route it into a `world/conventions/*.md` file named
   in the skill's `conventions:` front matter — not inline, not a rule file. Keeps it portable.

   Structure:
   - YAML front matter: name, description, triggers (internal only), parameters, tools_used
   - **`forged: true`** — MANDATORY self-identifying tag. Without this, the skill
     is indistinguishable from a framework-essential skill. Pair with `forged_by:{agent}`,
     `forged_date:"{YYYY-MM-DD}"`, `forged_from:{gap-id}` if gap-derived. `/verify-learning`
     Section FST enforces consistency with `world/forged-skills.yaml`.
   - `user-invocable: false` (hyphen per Claude Code spec — underscore is NOT recognized)
   - `tools_used: [Bash, WebFetch, ...]` — which Claude Code tools this skill requires
   - `companion_scripts: [world/scripts/xxx.sh, ...]` — if companion scripts exist
   - `description:` — THE most important field. Follow the ## Writing Effective
     Descriptions section exactly — a vague description that rarely fires is worse than not forging.
   - If companion scripts exist: add "## Restricted Operations" section mandating
     their use. Example: "MUST use `world/scripts/data-list.sh`, never raw access"
   - Step-by-step procedure extracted from encounters
   - Input/output contract with parent skill
   - Error handling section
   - **MANDATORY `## Return Protocol` section** (appended at end, canonical form):
     ```
     ## Return Protocol

     See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
     The terminal action is {describe the last expected tool call for this skill}.
     Never end with a text summary.
     ```
     Non-optional — `/verify-learning` greps for it; skipping it fails verification and kills
     the loop if the skill runs mid-iteration.

3.1. **Post-write tag check** — IMMEDIATELY after writing the new SKILL.md,
   verify the `forged: true` tag landed (Step 3 is fallible under context pressure; without
   this the forge->detection gap is unbounded — Section FST fires only when `/verify-learning` runs).

   ```
   Bash: grep -E "^forged:\s*true\b" .claude/skills/{new-skill-name}/SKILL.md \
       || { echo "ERROR: forged: true tag missing from new SKILL.md — fix before Step 4" >&2; exit 1; }
   ```

   On failure: re-open the SKILL.md, add the `forged: true` + `forged_by:` +
   `forged_date:` + (if applicable) `forged_from:` block right after `name:`,
   then re-run this check.

3.5. **Tier-1 skill-quality gate** (earn-the-keep Phase 1, gate `eval-harness-forge-accept`):
   Before registration, the new skill must clear the 5-dimension quality bar.
   Score it on `skill-evaluate.sh`'s five dims (safety / completeness / executability /
   maintainability / cost_awareness), each good|average|poor -> 1.0|0.5|0.0. A new forge has no
   'before', so it is gated vs the human-competent baseline (all average=0.5) under
   `strict_improve` (epsilon=0): it must BEAT the mean — ties rejected.

   ```
   Bash: bash core/scripts/skill-edit-gate.sh gate \
       --new-judgments '{"safety":"<good|average|poor>","completeness":"<good|average|poor>","executability":"<good|average|poor>","maintainability":"<good|average|poor>","cost_awareness":"<good|average|poor>"}' \
       --skill-name "{new-skill-name}" --caller "forge-skill:Step3.5"
   # skill-edit-gate.sh wraps core/scripts/skill_edit_gate.py and resolves python3 via
   # _paths.sh; the former `py -3` spelling needs a box-level `py` shim (python-invocation.md).
   # Each value is the FULL WORD good, average or poor -- the gate refuses
   # abbreviations (a Body copied "g" from an earlier <g|a|p> placeholder here
   # and read the refusal as a BLOCK; 2026-08-30).
   # exit 0 = PASS  -> proceed to Step 4 registration.
   # exit 1 = BLOCK -> the gate already logged the verdict to meta/gate-firings.jsonl
   #          (id eval-harness-forge-accept) AND appended the rejected edit to
   #          meta/skill-rejected-edits.jsonl (negative memory). Do NOT register:
   #          STOP, revise the SKILL.md to fix the weakest dim(s), then re-run.
   # exit 2 = MALFORMED CALL, not a verdict (bad JSON or a judgment outside the
   #          three words); nothing was logged. Fix the call and re-run.
   ```
   For a refactor of an EXISTING skill pass `--old-judgments` + `--policy no_regression
   --epsilon 0.02` instead. Every verdict is telemetered to `meta/gate-firings.jsonl`.

3.6. **Companion-script dogfood gate** (correctness-critical forges only; g-115-2665):
   Step 3.5 scores the SKILL.md TEXT, not whether the companion script produces CORRECT
   OUTPUT. For a gap whose companion script is a verifier (emits pass/fail), a computation
   (derives a value other code trusts), or a state-mutating op, dogfood it on synthetic
   fixtures BEFORE registration:

   - Build the smallest PASS fixture, FAIL fixture, and (if the script has an edge
     mode) one EDGE fixture that should each drive a distinct verdict.
   - Run the script on each; assert the emitted verdict/value matches the expected
     one, AND for state-mutating scripts that the side-effect landed and any
     restore left no residue (byte-verify against a backup).
   - A script returning the SAME verdict on the PASS and FAIL fixtures is VACUOUS
     (no discriminating power — mirrors guard-1220's two-way proof + rb-4133); do
     NOT register it. Fix, re-run, register only when PASS→pass / FAIL→fail and
     side-effects verify.
   - **If the suite carries a SUMMARY assertion as its anti-vacuity guard, mutate
     against THAT ASSERTION ALONE — not against the suite as a whole** (guard-1793).
     Rationale (g-335-439; distinct from guard-1220 self-supplied / guard-920 wrong-shape /
     guard-1462 absent-layer): core/config/rationale/forge-skill-gates.md.
   - **NAME the layers your fixture seam EXCLUDES** (guard-1462). Wherever the
     injection point is a silent scope declaration — everything UPSTREAM is unfalsifiable by any
     fixture (the SELECT-vs-INTERPRET split). State excluded layers in the forge log. Rationale:
     core/config/rationale/forge-skill-gates.md.
   - **Run it LIVE at least once before registration** when the script's
     correctness depends on an EXTERNAL SYSTEM (remote fs, API, remote store) — one real
     end-to-end run against the real source. It ADDS to the fixtures (they prove the interpreter
     discriminates; the live run proves the excluded upstream layers). BUDGET IT AS A
     SUCCESS-PATH AUDIT: for every write, read the record back and DIFF stored vs supplied; for
     every non-zero exit, read the contract first — a success that stores the wrong thing is
     unreachable by fixtures (g-115-4466; rb-6343/guard-2329). Rationale (why not redundant, a
     THIRD failure mode, g-250-269): core/config/rationale/forge-skill-gates.md.

   For a verifier / state-mutating script the `mutation-proof-regression-test` forged skill
   (`core/scripts/mutation-proof-test.sh`) IS this harness; a pure computation needs a 3-fixture
   inline assertion. SCOPE: verification / computation / state-mutating gaps ONLY — a thin API
   wrapper (one documented command, no correctness-critical branch) is EXEMPT (note it in the log).

   JUDGE THE EXEMPTION PER SUBCOMMAND, NEVER PER SCRIPT (g-115-3475, rb-5355).
   A companion script BUNDLES subcommands of heterogeneous risk; a whole-artifact verdict
   launders the riskiest through the average. Walk the subcommand list, one verdict per entry
   (guard-1220, rb-4004, rb-4124). Rationale (launch-env-server-session): core/config/rationale/forge-skill-gates.md.

4. **Register in Forged Skills** (`world/forged-skills.yaml` + git-commit the body):
   - **BODY GATE FIRST — the registry row may not be written until this exits 0**
     (g-115-9043; the gate, not this sentence, is what enforces it — guard-399):
     ```bash
     bash core/scripts/forged-skill-body-gate.sh --skill {new-skill-name}
     ```
     rc=0 → proceed. rc=1 → **STOP**: do not add the row, do not post to the
     board, do not report the forge done. Write the body at
     `.claude/skills/{new-skill-name}/SKILL.md` and re-run. rc=2 → you passed no
     skill name; a usage error is NOT approval.
     WHY: a registry row over an absent body is a PHANTOM registration (guard-2242, rb-10227);
     the gate checks DISK PRESENCE at the load path, not catalog listing, because a script cannot
     read the model's catalog (guard-7539, which supersedes guard-2335). Rationale:
     core/config/rationale/forge-skill-gates.md.
   - Add entry under `skills:` with `parent`, `type`, `forged_date`, `forged_by: {agent-name}`, `gap_ref`, `triggers`
   - **AMENDING an EXISTING row (adding a trigger, fixing a `companion_scripts`
     path, appending a `note`): you MUST also set `amended_at` to the current
     naive ISO timestamp** (`date +%Y-%m-%dT%H:%M:%S`). This is not bookkeeping —
     it is what makes the amendment SURVIVE: `merge_forged_skills` resolves same-name conflicts
     WHOLE-RECORD, and an amendment (no new field, no bumped date) can lose to an untouched peer
     via a `_canon` tiebreak. `amended_at` is tier 0 of `_merge_forged_skill` (guard-1153).
     Rationale (the 10-to-6 loss): core/config/rationale/forge-skill-gates.md.
   - **Verify the row landed** — do not assume. `bash core/scripts/backend-cat.sh
     head world/forged-skills.yaml` prints the authoritative size/version plus a
     `[match]`/`[DRIFT]` verdict, then re-read the row. Two rows were lost this way while
     `mirror-health.sh` read `healthy` throughout.
   - **Git-commit the skill body for fleet distribution** (g-115-2373, 2026-07-16):
     `git add .claude/skills/{new-skill-name}/` — the iteration close-commit sweeps
     it to origin; every fleet box pulls it on its next `iteration-push`. `.claude/` is NOT an
     own-cloud governed root, so a gitignored body strands on its birth box (g-115-2373). Do NOT
     write a nested `.gitignore` and do NOT add a ROOT `.gitignore` line — both ignore forms are
     retired; disjoint new skill DIRS cannot conflict (g-115-2272); seed purity is auto-derived
     (g-306-88). Rationale: core/config/rationale/forge-skill-gates.md.
   - Do NOT touch `_tree.yaml` or `_triggers.yaml` — those are static framework files

5. **Update Skill Gaps** (`meta/skill-gaps.yaml`):
   - Set gap `status: forged`
   - Set `forged_into: {skill-name}`
   - Set `forged_date: {today}`

6. **Announce on Board** — Post to the message board so other agents discover the new skill:
   ```
   echo "Forged skill: {skill-name} (from gap {gap-id}). Type: {type}. Parent: {parent-skill}. Path: .claude/skills/{skill-name}/" | bash core/scripts/board-post.sh --channel general --tags forge,{skill-name},{type}
   ```
   IF board post fails: log warning, do NOT abort — board is non-critical.

7. **Notify the user** about the newly forged skill.
   (Check world/forged-skills.yaml for a skill whose triggers match "notify the user" and
   invoke it — subject "New Skill Forged: {skill-name}", message naming the skill/type/parent/
   location + "a validation goal will test it over 3 invocations". If none is registered, fall
   back to a `participants:[agent,user]` goal via aspirations-add-goal.sh. Never block on notify failure.)
   - IF notification fails: continue (best-effort)

8. **File a Follow-up Successor ONLY If There Is Real Work** — decide before filing; file NOTHING
   when the forged skill is complete on its own. A placeholder "Validate forged skill" goal that
   only asks for 3 invocations is noise (the owner closed 14 of them as noise on 2026-10-27; the
   10 still live all stayed uncompleted). File a successor ONLY when it names BOTH:
   (a) the UNCARRIED pieces — the parts the forge did NOT carry, each with a named source (the
   encounter log, a prior goal's note, or a measured gap), and
   (b) an EVIDENCE rule — the measurement that proves the successor is done.
   - Find the relevant aspiration: Bash: `load-aspirations-compact.sh` → IF path returned:
     Read it (IDs, titles, categories) and pick the aspiration whose category the skill serves.
   - IF the successor names both (a) and (b), file it with ONE call, the goal JSON on stdin. Never
     rewrite the whole aspiration to add one goal (`aspirations-add-goal.sh` is this skill's
     terminal action):
     ```
     Bash: echo '{"title":"<successor title naming the uncarried pieces>","priority":"MEDIUM","participants":["agent"],"category":"{category}","description":"<what the forge did NOT carry, each piece with its named source; then the evidence rule that proves this is done>","origin_signal":"idea:forge-skill-{skill-name}"}' \
       | bash core/scripts/aspirations-add-goal.sh <asp-id>
     ```
   - IF it names neither (the skill is complete), file nothing and skip straight to Step 9. Do NOT
     file a bare "invoke 3 times" placeholder.
   - (User notification already sent in Step 7 — do not send a second notification here.)

9. **Report** — Summarize what was created, where it lives, and what triggers it.
   - If companion scripts were created: list them with their purpose and usage

### `/forge-skill check` — Audit both trees for coherence

1. Bash: `bash core/scripts/forge-registry-audit.sh` — one JSON verdict (`ok`,
   `warn` or `fail`; rc 2 = a store unreadable, which is never a pass). It runs
   the registry/tag audit (orphan dirs, registered-but-absent), the forge-claims
   audit (forged gaps have an artifact, every `gap_ref` resolves, present bodies
   are git-tracked) and the skill-gaps schema check, then checks `forged_by` on
   every entry and each entry's `parent` tree node at EXPLOIT+ (a warning only).
2. A registered-but-absent body on THIS box may be a pull that has not landed:
   check `git log --all -- .claude/skills/{name}/` before calling it lost.
3. **Report** — the verdict, then each `findings` line and `tree_notes` line.

### `/forge-skill dismiss <gap-id>` — Reject a gap

1. Bash: skill-gap-index.sh --id <gap-id>
2. Set gaps[i] `status: dismissed`
3. Set `dismissed_reason: "manual dismiss via /forge-skill dismiss"`
4. Set `dismissed_date: {today}`
5. The gap remains in the registry (never delete) but is excluded from forge eligibility

## Writing Effective Descriptions (MANDATORY)

Normative excerpts from Anthropic's best-practices doc
(https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices); the
`pre-forge-description-check` step of Step 3 validates against this list.

### Hard constraints (from Anthropic spec)

- **Non-empty, max 1024 characters.** The harness rejects longer descriptions.
- **Front-load the key use case** — each frontmatter entry shares a 1,536-char
  budget across fields. Put what+when in the first sentence.
- **No XML tags** in the description string.
- **Third person only.** The description is injected into the system prompt.
  POV drift breaks discovery.

### What to include

Every description MUST contain BOTH:

1. **What the skill does** — a concrete action verb + object, in third person.
2. **When to use it** — explicit triggers: user phrases, internal conditions,
   upstream-skill events, file patterns, state transitions.

### Be "pushy" — counter the undertrigger bias

Claude tends to undertrigger skills. Use assertive phrasing so borderline
cases still fire:

- "Use whenever the user says ..." (preferred)
- "Fires when ..." (for event-driven skills)
- "MUST use this skill — never raw X ..." (for canonical-path requirements)

### Good / bad examples

Good (pushy, third-person, what + explicit triggers):

```yaml
description: "Generates a commit message by analyzing the staged git diff.
  Use whenever the user asks for help writing a commit message, says 'commit
  this', or the agent has staged changes ready to commit but no message yet.
  Always prefer this skill over asking the user to write the message by hand."
```

Bad: `"I can help you generate commit messages"` (1st person), `"Helps with documents"`
(vague), `"Commit message generator for git diffs"` (3rd person, no triggers).

### Trigger phrases to include verbatim

When the skill addresses a known user-phrasing pattern, quote the user's literal words in the
description — Claude matches surface form as well as semantics (e.g. `notify-user` lists
"notify the user", "alert the user", "email the user").

### Naming (lightweight)

- `name` max 64 chars, lowercase + digits + hyphens only.
- Anthropic prefers **gerund form** (`processing-pdfs`) for new skills, but
  action-oriented (`process-pdfs`) and noun-phrase (`pdf-processing`) are
  acceptable. This agent's existing convention is `{verb}-{domain}-{noun}`
  (see Forge Naming Convention below); follow it for consistency unless the
  skill obviously maps to the gerund form.
- Reserved words forbidden: `anthropic`, `claude`.

### Pre-forge description check (enforced in Step 3)

Before writing SKILL.md, validate the candidate description against this
checklist. If any line is FAIL, rewrite the description before proceeding:

- [ ] Length: non-empty, ≤ 1024 chars
- [ ] POV: third person throughout (no "I", "you", "we")
- [ ] Contains a concrete action verb describing what the skill does
- [ ] Contains explicit triggers — user phrases, events, or conditions
- [ ] Uses pushy/assertive phrasing ("Use whenever", "MUST use", "Fires when")
- [ ] No XML-tag-shaped placeholders — use `{foo}` instead of `<foo>`. The
      description is injected verbatim into Claude's system prompt, and `<word>`
      is parsed as an unclosed XML block that corrupts downstream context.
      Math operators (`>=`, `<=`) are fine. **DO NOT WEAKEN THIS RULE** — it
      is the single highest-priority constraint on the description field.
- [ ] Front-loaded: the first sentence alone is sufficient for Claude to
      decide whether to fire the skill
- [ ] Includes the user's literal phrasing where known (verbatim quotes)
- [ ] Does NOT list implementation steps (those belong in the body)

When forging from a gap, include the gap's `encounter_log` user phrases verbatim.

## Forge Naming Convention

New skill names follow kebab-case and describe the action:
- `check-{domain}-{data}` (e.g., check-stock-prices, check-weather-forecast)
- `fetch-{source}-{type}` (e.g., fetch-api-scores, fetch-news-sentiment)

Pattern: `{verb}-{domain}-{noun}` — keeps names scannable and predictable.

## Constraints

- Maximum 100 total skills (base + forged combined)
- Only forge when developmental gate is met (CALIBRATE+ for utility gaps, EXPLOIT+ for analytical gaps)
- Forged skills are always `user-invocable: false` (internal sub-skills — hyphen per Claude Code spec)
- Never forge a skill that duplicates an existing one. Do the overlap check BY
  HAND. Per guard-4841 and guard-2119, do NOT reach for
  `skill-relations.sh read --similar {candidate_name}` here: it returns `[]` for
  EVERY input (guard-4841) — ZERO signal, not evidence of no overlap; even a working matcher
  wouldn't suffice (overlapping procedures share no name tokens; guard-2119). Instead grep the
  PROCEDURE'S OWN vocabulary across `.claude/skills/` and `core/scripts/`, grep `forged_from`
  across `.claude/skills/*/SKILL.md`, read the nearest neighbours' front matter. If a similar
  skill exists, strengthen it or register a `compose_with` relation. Rationale: core/config/rationale/forge-skill-gates.md.
- Always create a test aspiration goal after forging
- Gap registry is append-only (dismissed gaps stay, never deleted)

## Pre-Forge Checklist (run before committing to a forge)

Before executing the Forge Process, run this quality gate. If any item is FAIL, iterate — a
rushed forge becomes a zombie skill that undertriggers forever.

### Extension before forge — DO THIS FIRST (decided g-115-5533, 2026-08-11)

- [ ] Named the closest EXISTING skill and stated why it cannot absorb this gap.
      "None is close" is a valid answer; not having looked is not.
- [ ] Re-read the GAP RECORD itself, not a goal's paraphrase of it. gap-074 carried
      an "evaluate satisfied-by-extension first" instruction that the forge GOAL's
      description had dropped — executing from the goal text alone would have forged
      a skill the gap record said not to.
- [ ] If extension wins: add the capability to the existing skill (a companion script
      and an amended registry row is the usual shape), set the gap's status to
      `satisfied-by-extension`, and do NOT create a SKILL.md.

**Why this is a gate and not a suggestion.** A forge is not free and its cost is
permanent: Claude Code loads every description at startup, so each SKILL.md is standing
per-turn weight forever, while extension costs zero; the corpus is an additive ratchet and
`max_skills` is ratchet-down-only. Enforced-by-visibility only (`/verify-learning`
`skill-corpus-count-under-cap` counts dirs; nothing refuses a forge). Rationale (the measured
116-vs-100 overrun): core/config/rationale/forge-skill-gates.md.

### Discovery signal
- [ ] Description passes all items in "Writing Effective Descriptions" → Pre-forge description check
- [ ] Name follows the `{verb}-{domain}-{noun}` convention and is not a reserved word
- [ ] At least one verbatim user phrase from the gap's encounter_log appears in the description
- [ ] An independent reader of ONLY the description can predict when the skill will fire

### Body quality
- [ ] Body is ≤ 500 lines (Anthropic guidance; split into reference files if longer)
- [ ] Every action is described with imperative language, not suggestions
- [ ] Reference files (if any) are one level deep from SKILL.md, not nested
- [ ] No time-sensitive info (no "before August", "after the 2026 migration")
- [ ] Contains a `## Return Protocol` section (non-optional — see `.claude/rules/return-protocol.md`)

### Domain integration
- [ ] If the skill touches restricted resources (SSH, API, remote storage), a companion
      script under `world/scripts/` enforces the access boundary — SKILL.md
      mandates its use with "MUST use ... never raw ..."
- [ ] Credentials resolved via `core/scripts/env-read.sh` — none hardcoded
- [ ] `conventions:` front matter lists every convention the body references
- [ ] `companion_scripts:` front matter lists every script the skill shells to
- [ ] `minimum_mode` reflects the write surface (reader / assistant / autonomous)

### Validation
- [ ] A test goal is queued to exercise the skill 3 times before it is trusted
- [ ] Entry added to `world/forged-skills.yaml` with `forged_by`, `gap_ref`, `triggers`
- [ ] Skill body staged for the fleet: `git add .claude/skills/{new-skill-name}/` ran clean, `git check-ignore .claude/skills/{new-skill-name}/SKILL.md` exits 1, and NO nested `.gitignore` was written (ignore forms retired — bodies are git-distributed; g-115-2373)

If any item is FAIL, fix it or abort and re-queue the gap. Forging a skill that never fires
does not clear the gap; it just moves the problem to the skill registry.

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
The terminal action is the last `aspirations-add-goal.sh` (test goal) or
`skill-relations.sh` write. Never end with a text summary of the forge.

**Before reporting the forge done, re-run the body gate** (g-115-9043). Step 4
gated the registry write; this re-run gates the CLAIM OF COMPLETION, and they
are not the same moment — the coach incident ended with a model announcing
success over an empty skill directory, so "I registered it" and "a body exists"
must be established separately:

```bash
bash core/scripts/forged-skill-body-gate.sh --skill {new-skill-name}
```

rc≠0 → the forge is NOT done. Say so plainly, leave the validation goal open,
and do not post a "forge-skill,complete" board message. Note what this can and
cannot prove: it confirms a loadable body, NOT that the skill will trigger. On Claude Code
2.1.283 a skill written mid-session is announced in a "skills available" reminder about 45 s
later and can fire in its own session (guard-7539, superseding guard-2335). So test triggering
only after that reminder has listed the skill. Before it, and on a harness that loads skills
only at startup, never revise a description because the new skill did not fire.
