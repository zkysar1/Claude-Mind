---
name: fresh-eyes-code
description: "Use whenever a specific artifact set needs adversarial bug-hunt review — on-demand fresh-eyes code review that mode-flips the reviewing agent into adversarial posture (not confirmation) and systematically probes error paths, edge cases, platform-specific behavior (Windows subprocess / CRLF), locking, race conditions, schema assumptions, and N-agent correctness for coordination code. Fires when guard-343 trips after a deep state-update with material core/ changes, when g-248-07 / g-248-08 run the shape-β cross-agent recurring review, or when the user invokes /fresh-eyes-code directly. Produces a findings report with a severity tag (invalidates|constrains|enables|informs) and publishes to the board. Distinct from /fresh-eyes-review (portfolio + self meta-review, every 25 goals) — this skill is code-level on a named artifact."
user-invocable: true
triggers:
  - "/fresh-eyes-code"
  - "fresh eyes code"
  - "code review bug hunt"
  - "adversarial code review"
tools_used: [Bash, Read, Grep, Glob, Skill]
companion_scripts: [core/scripts/fresh-eyes-code-io.sh]
conventions: [board, experience, journal, reasoning-guardrails]
minimum_mode: assistant
execution_history:
  total_invocations: 0
  outcome_tracking:
    successful: 0
    unsuccessful: 0
    success_rate: 0.0
  last_invocation: null
revision_id: "skill-bootstrap-fresh-eyes-code-553037"
previous_revision_id: null
---

# /fresh-eyes-code — On-Demand Adversarial Code Review

Review a specific set of files as if seeing them for the first time, with an
explicit mandate to **find bugs, not confirm correctness**. The author-at-write-time
perspective is the worst possible one for catching structural defects — this skill
schedules the mode-flip and produces a findings report regardless of outcome.

## Inputs

```
/fresh-eyes-code <path>[ <path>...]         — Review explicit paths
/fresh-eyes-code --goal <goal-id>            — Review files touched by goal's experience trace
/fresh-eyes-code --since <timestamp>         — Review files git-changed since <timestamp>
/fresh-eyes-code --since <timestamp> --author <agent>   — Only that agent's changes (β use-case)
```

All sub-commands produce the same review format and findings output.

## Step 0: Load Conventions

`Bash: load-conventions.sh board experience journal reasoning-guardrails`

Read only the paths returned. If output is empty, all conventions already loaded —
proceed to next step.

## Phase 1: Assemble Target Set

```
Bash: mkdir -p agents/<agent>/temp/scratch/<SID> && bash core/scripts/fresh-eyes-code-io.sh assemble \
        (<path>... | --goal <goal-id> | --since <timestamp> [--author <agent>]) \
        --snapshot-to agents/<agent>/temp/scratch/<SID>/fresh-eyes-code-sigs.json
target_files  = .target_files      # already capped
skipped_count = .skipped_count     # .skipped lists the remainder
missing       = .missing           # explicit or --goal paths that do not exist
```

The script owns what this phase used to spell out, so the rules live in one
place:

- **Sources.** Explicit paths keep argv order. `--goal` reads
  `experience-read.sh --goal` (each record's content_path, then the repo paths
  its text names). `--since` calls `cross-agent-recent-changes.sh --since
  <timestamp> [--agent <agent>]`, the canonical query and the single source of
  truth for the git-identity intersection; do not re-describe it here.
- **The 20-file cap is code, not prose** (the role `head -20` used to play
  here). It keeps the FIRST 20 in assembled order, so that order decides what
  is reviewed: for `--since` the producer's review-priority order, code roots
  first, newest-first within each tier. Nothing re-sorts it: sorted order put
  .claude/ and agents/ ahead of core/ and kept 0 code files (g-115-11171).
- **Review-time hashes are taken NOW** (g-115-11266), before any pass reads a
  file and before any fix can land, into the snapshot file. Phase 5b records
  THESE; hashing at 5b would sign text no reviewer saw. The snapshot is a file,
  so it survives a context compaction mid-review. No snapshot is written for
  an empty set.
- Exit 1 means a read failed (`failures` names it); review what came back and
  say in the Phase 4 finding which source could not be read.

If target_files is empty, do NOT short-circuit. Fall through — Phase 4 emits a
single `informs` finding ("no target files under filter") and Phase 5 publishes
it. The board post IS the record that fresh-eyes ran; do not invent a separate
logging sink (`journal-add.sh` is a session-index, not a telemetry channel —
see Return Protocol below).

If `skipped_count > 0`, include the count (and the skipped remainder if
feasible) in the Phase 4 finding body so downstream consumers see the cap
fired. Do not raise the cap inline — if a review legitimately needs more than
20 files, invoke `/fresh-eyes-code` twice on disjoint subsets.

## Phase 2: Mode-Flip Prime

Explicitly prime the review context before reading any target file. This is the
STRUCTURAL purpose of the skill — without the mode-flip, the author-context
perspective persists and the review produces rubber-stamping instead of bugs.

```
Review posture for this invocation:
- This code is broken until proven otherwise.
- Every error path that was not explicitly tested is suspect.
- Platform-specific behavior (Windows CRLF, subprocess path mangling,
  file-locking, case-sensitivity) is a first-class concern, not an
  afterthought.
- Locking, race conditions, and schema assumptions require proof, not
  plausibility arguments.
- For coordination code: test N-agent correctness, not just the 2-agent
  author-intended case.
- A finding of "no bugs" is a POSITIVE result that must be explicitly
  asserted after exhaustive probing, not the default outcome.
```

Output the posture block at start-of-review so the reasoning trace preserves the
mode-flip (verifies it happened — see rb-384 for why this matters).

## Phase 3: Systematic Probe

For each target file, probe these dimensions in order. Most files will surface
0 findings for most dimensions — that's fine, the probe still ran.

### 3.1 Platform / Subprocess

- Does any subprocess call pass an absolute Windows path as a bash argument?
  (Tripwire: rb-350 family — Windows backslashes and `_paths.sh` CRLF mangling.)
- Does any Bash-invoked command rely on `\r\n` line endings being absent?
  (Tripwire: Git checkout translating LF→CRLF on Windows breaks shell scripts.)
- Is `sys.executable` used directly for child Python, or routed through `bash`?
  (`bash` adds a failure mode that direct `sys.executable` avoids.)
- When auditing python-invocation consistency in any file, grep for ALL
  `python3` occurrences — NOT just the `python3 -c` form. For each match,
  classify it as one of:
  - `-c` form  (e.g., `python3 -c "..."`)
  - script-path  (e.g., `python3 path/to/script.py`)
  - heredoc  (e.g., `python3 <<'PYEOF'`)
  - other  (env probes, version checks, shebangs)
  Report the full count + per-class breakdown in the finding. (Tripwire:
  g-115-478 fresh-eyes review F-004 named 6 bare `python3` callsites in
  `stop-hook.sh` when the actual count was 8 — lines 80 (`capture-insights.py`
  script-path call) and 218 (`PYEOF` heredoc) were missed because the
  reviewer's grep covered only the `-c` form. Partial coverage produces
  consistency goals that close at 75% with the remainder silently inconsistent.)

### 3.2 Concurrency / Locking

- Does any write path call a locked-append helper (`locked_append_jsonl`,
  `_fileops.with_lock`, etc.), or is it a bare `open(...,'a')` that can corrupt
  under concurrent writes?
- Does any read-then-write sequence hold a lock between read and write, or is
  there a TOCTOU race?
- Does any script read agent-local paths from env vars that can race with
  PreToolUse hook injection?

### 3.3 Error Paths

- Does every `subprocess.run(...)` check `returncode` or use `check=True`?
- Does every `json.loads` guard `JSONDecodeError`? Does every `yaml.safe_load`
  guard `YAMLError`?
- Does every "skipped (tool error)" branch actually propagate the error message
  in the reason field, or does it silently swallow the exception?
- Does fail-open policy mean "we don't block real work" or "we silently produce
  false positives"? (Different failure modes — the code should be explicit.)

### 3.4 Schema Assumptions

- Does the code read a JSONL/YAML field by name without verifying the field
  exists in the current schema? (Tripwire: rb-245 zero-count-gate — auditing a
  field that was renamed.)
- For positive file-state claims: does the code read the file in-turn before
  asserting its contents? (Tripwire: rb-365 positive-state-gate.)

### 3.5 N-Agent Correctness (Coordination Code Only)

Applies to files under `core/scripts/` that touch `team-state.yaml`, `board/`,
`insight-trigger`, `goal-duplication`, or any `agent_status.<name>` reference.

- Does the code filter by `completed_by != self_agent`, or does it enumerate a
  hardcoded "partner"? (Tripwire: recent `goal-duplication-gate.py` refactor —
  `_partner_of` was N-agent incorrect.)
- Does any git filter use `--author=<name>`? If yes, AND both agents share a
  git identity, the filter is a no-op.
- Does any check iterate `others[0]` or `others[0:1]` where an N-agent world
  would need iteration over all others?

### 3.6 Silent Failure Catalog

- Any command with `-sf`, `-q`, `2>/dev/null`, `--silent`, `--quiet`? (Tripwire:
  .claude/rules/verify-before-assuming.md Rule 4 — silent failures are ZERO
  signals, not one.)

### 3.7 Drift-Invited Patterns

- Does the code's behavior depend on LLM-discretionary step compliance, or is
  it script-enforced? (Tripwire: drift from rules/learning-philosophy.md —
  LLM-gated steps drift, bash-gated steps don't.)
- Does the code re-validate a claim that bash already enforced, or accept the
  claim at face value?

## Phase 4: Record Findings

For each bug found, produce a finding record. Group related bugs under the same
file heading.

```
finding_id: <agent>-fec-<short-title-slug>-<YYYYMMDDhhmm>
file: <path>
severity: invalidates | constrains | enables | informs
  - invalidates: the bug makes the file wrong for its stated purpose (cross-agent
    insight_trigger should route)
  - constrains: the bug narrows the file's correct use (partner should note)
  - enables: no bug, but a latent capability worth highlighting (informational)
  - informs: observation only, no action needed
summary: <1-line what is wrong>
evidence: <file:line or line range, plus exact symbol/pattern matched>
evidence_snippet: <1-5 lines copied VERBATIM from the cited file; never paraphrased>
probe_dimension: platform | concurrency | error-paths | schema | n-agent | silent | drift
suggested_fix: <concrete action or null if "investigate first">
```

IF no bugs found after exhaustive probe — OR target_files was empty (Phase 1):
produce ONE finding with `severity: informs`, summary "No bugs surfaced under
7-dimension fresh-eyes probe ({probe list})" for the probed case, or
"fresh-eyes-code invoked with no target files under the given filter" for the
empty case. No evidence. Zero-finding and zero-target are BOTH positive signal
— a review that ran is not the same as a review that was skipped. Always emit
at least one finding so Phase 5's board-post has something to publish.

Continue to Phase 4.5.

## Phase 4.5: Finding Filter (asymmetric fact-check, g-115-11574)

`invalidates` and `constrains` findings become insight triggers and then goals, so
a false positive costs real fleet churn, and nothing between Phase 4 and Phase 5
challenges one. Dropping a TRUE finding is silent and unrecoverable; keeping a
false one costs a reader seconds. So the filter defaults to KEEP.

```
FIRST, mechanically (g-115-11573): pipe `findings` as JSON through
`py -3 core/scripts/finding-snippet-check.py`. It does a `grep -F`-style match of every
`evidence_snippet` line against the cited file; a miss (or no snippet) downgrades the
finding to `informs` with " (citation unverified)". Use its output as `findings`.
FOR EACH finding in findings WHERE severity in ["invalidates", "constrains"]:
    Read the cited file and evidence line(s) again (in this turn, not from memory).
    The checker is not the finding's author: when Phase 3 ran through delegated
    reviewers, the posting agent is the checker; when this agent reviewed inline,
    spawn one fresh-context subagent for the check (as /fresh-eyes-close does).
    REMOVE the finding on exactly two grounds, and no other:
      A. ABSENT: the construct the finding describes does not exist in its file
         (the named symbol, call or line is not there).
      B. CONTRADICTED: one specific line literally contradicts the finding's
         central claim, with no inference chain needed to see it.
    PROTECTED-SUBJECT VETO: NEVER REMOVE, even when the checker is confident, a
    finding whose subject is:
      memory or bounds, concurrency or locking, declaration consistency (a name
      defined one way and used another), a behaviour or compatibility change, or
      an accepted-but-unused parameter. Keep it and let the reader judge.
    A removal is LOGGED, never silent: append to `removed_findings` the finding_id,
    the ground (A or B) and the disproving file:line with the line quoted.
IF every finding was removed: emit the Phase 4 zero-finding `informs` record, so
Phase 5 still has one finding to publish.
```

Phase 5 publishes `findings` as filtered, and adds each `removed_findings` entry to
the board post body under "Removed by Phase 4.5", so a wrongly removed finding can be
restored by its reader. Adapted from the idea in open-code-review's review filter
(a fact-checker that defaults to approve); no prompt text is copied.

## Phase 5: Publish Findings

Add each finding's `body` (its post text, with the "Removed by Phase 4.5" block
above) to `findings`, write the list as JSON to
`agents/<agent>/temp/scratch/<SID>/fresh-eyes-code-findings.json`, then:

```
Bash: bash core/scripts/fresh-eyes-code-io.sh publish \
        --findings-file agents/<agent>/temp/scratch/<SID>/fresh-eyes-code-findings.json \
        --source-tag <guard-343 (α) | g-248-07 or g-248-08 (β) | user-invocation (γ)> [--author <reviewed agent>]
```

It tags each finding (`invalidates`/`constrains` as `insight_trigger` posts for
`insight-trigger-gate.py`; any severity but those and `enables` as `informs`) and posts it through `board-post.sh`. `--author` routes
`invalidates`/`constrains` to the reviewed agent; α and γ pass none, because the
gate skips self-triggers. A `FAILED` line is a post that did not land: re-run
`publish` with that finding alone. `NO-ID` may have landed: check the board
first. `REFUSED` means nothing was posted: fix that finding and re-run. Why each
tag, and the two consumers: `fresh-eyes-code-io.py` `tags_for`.

## Phase 5b: Cross-Agent Coverage Tracking (g-115-291 / rb-593)

After all Phase 5 board-posts complete, write the reviewed file set + timestamp
to `world/team-state.yaml` so the partner agent's next `post-state-update-gate.sh`
cooldown can subset-suppress files this review just covered. Without this write,
each agent's gate sees only its own per-agent `fresh_eyes_last_fire` (WM) and
re-dispatches files the peer already reviewed within the cooldown window.

Rationale (option b' from g-115-288 / rb-593): per-agent WM cannot bridge
cross-agent. team-state is the canonical shared world state — same pattern
`recent_completions` and `agent_status.<agent>.in_flight` already use.

```
# SKIP if target_files is empty: an empty record adds noise without shielding anything.
IF count(target_files) > 0:
    Bash: bash core/scripts/fresh-eyes-code-io.sh record \
            --files-json '<target_files as JSON>' \
            --snapshot agents/<agent>/temp/scratch/<SID>/fresh-eyes-code-sigs.json
```

The script writes `agent_status.${MIND_AGENT}.last_fresh_eyes_run` through
`team-state-update.sh` with `files`, `time`, `count` and `content_signatures`
(g-115-573: so the cooldown can detect amend-after-review; path-match alone
false-suppresses when a later commit covers the same paths with different
content, and pre-573 records with no content_signatures fall through to the
path-only check in the reader). Signatures come from the Phase 1 snapshot only,
never from hashing the files now (g-115-11266): a fix made after the review
would be signed as reviewed. A missing snapshot, or a file it lacks, takes the
"no-snapshot" sentinel with a warning, and the reader counts that file NOT
covered, so a later edit still gets a partner review (g-115-15441). The snapshot
path carries <SID>, so a Phase 1 call skipped or run under a different SID
leaves it absent and every file takes the sentinel. Use the SAME <SID> in both
calls.

**Fail-open**: a team-state write failure does NOT block the review record.
Phase 5 board posts are the durable record of fresh-eyes invocations
(retrievable via `--tag fresh-eyes-code`); `last_fresh_eyes_run` is the
cooldown signal, not the audit trail. A file unreadable at
Phase 1 has no hash in the snapshot, so it takes the no-snapshot sentinel and
the reader counts it not covered.

**Schema** (documented in `core/config/conventions/coordination.md` →
"`last_fresh_eyes_run` Field — Cross-Agent Coverage Window"):

```
agent_status.<agent-name>.last_fresh_eyes_run:
  files: ["path/relative/to/repo", ...]   # unique reviewed paths, capped at 20
  time: "ISO 8601 local timestamp"
  count: N                                 # len(files)
  content_signatures:                      # g-115-573 amend-detection
    "path/relative/to/repo": "<sha1[:12]>" # content hash at review time
    ...                                    # missing path = no sig (path-only fallback)
```

**Consumer**: `core/scripts/post-state-update-gate.sh` cooldown block. Reads
`agent_status.*.last_fresh_eyes_run` for ALL non-self agents within
`COOLDOWN_HOURS`. For each candidate path P in the current change set:
sig-bearing records with matching hash → covered; sig-bearing records with
mismatching hash → NOT covered (amend detected, ignore path-only fallback);
records without `content_signatures` (or path P missing from the dict) →
path-only coverage (legacy / backward-compat). Suppress dispatch only when
all candidate paths are covered by at least one source.

## Phase 6: Recurring-Goal Close (Shape β Only — Terminal)

If called from g-248-07 or g-248-08:

```
summary = "reviewed N files, {F} findings ({inv} invalidates, {con} constrains, {ena} enables, {inf} informs)"
Bash: bash core/scripts/recurring-close.sh {goal-id} {routine|deep} --source {source} --summary "<summary>"
# deep if any finding.severity in [invalidates, constrains]; routine otherwise
```

This Bash call IS the terminal action for the β path. Do not append any text
after it — that would violate return-protocol.md.

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not
text. Terminal action depends on invocation source:

- **β path** (g-248-07 / g-248-08): Phase 6's `recurring-close.sh` call.
- **α path** (guard-343 post-state-update) and **γ path** (user `/fresh-eyes-code`):
  Phase 5b's `team-state-update.sh` call (cross-agent coverage tracking, runs
  unconditionally after Phase 5 when `count(target_files) > 0`). When
  `count(target_files) == 0` Phase 5b is skipped and Phase 5's `publish` call
  is the terminal — Phase 4 guarantees at least one finding
  (zero-bug case → `informs`; empty-target case → `informs`), so Phase 5 always
  fires at least one board-post.

**Critical — do not re-add a Phase 7 `journal-add.sh` call.** `journal-add.sh`
is a session-index writer expecting `{"session":N, "date":"...", "journal_file":"..."}`,
NOT a free-form telemetry sink. Two sibling skills (aspirations-spark, aspirations-select)
have explicit comments warning about this. The board posts from Phase 5 ARE the
durable record of fresh-eyes invocations; querying the board by `fresh-eyes-code`
tag retrieves them cross-agent. Single source of truth.

## Chaining

- **Called by**: User (direct `/fresh-eyes-code <path>`); guard-343 action_hint
  (post-state-update fresh-eyes on deep+large goals — shape α); g-248-07 / g-248-08
  recurring cross-agent reviews (shape β, 48h cadence).
- **Calls**: `fresh-eyes-code-io.sh publish` (publish findings through `board-post.sh` — terminal for α/γ paths),
  `recurring-close.sh` (β path — terminal), `experience-read.sh` (--goal mode),
  `team-state-read.sh` (--author mode), `load-conventions.sh`.
- **Reads**: target files (via Read tool), experience traces (--goal mode),
  team-state recent_completions (--author mode), git history via
  `cross-agent-recent-changes.sh --since <iso>` (that is the WRAPPER's own CLI
  flag; the wrapper filters on committer timestamp internally and does NOT pass
  `git log --since`, which is a traversal cutoff — g-115-6959 / guard-4539).
- **Modifies**: board findings channel (append), journal (append), recurring
  goal state (β path only). Does NOT modify the reviewed files — findings are
  advisory; fixes happen via follow-up goals.

## Relationship to Sibling Mechanisms

| Mechanism | Scope | Trigger | Level |
|-----------|-------|---------|-------|
| `/fresh-eyes-review` | Self + portfolio meta-review | Cadence (25 goals) or user pull | Portfolio |
| `/fresh-eyes-code` (this) | **Code-level on named artifacts** | **α guardrail, β recurring, γ user** | **Code** |
| `guard-343` | Triggers /fresh-eyes-code on deep+large goals | Post-state-update | — |
| g-248-07/08 | Cross-agent recurring /fresh-eyes-code | 48h cadence | — |
| `/simplify` | Quality/reuse review | User pull | Code |

`/fresh-eyes-code` is specifically for the bug-hunt mode-flip. `/simplify` is for
readability/reuse. `/fresh-eyes-review` is for portfolio-scale "are we working on
the right things" — different question entirely.
