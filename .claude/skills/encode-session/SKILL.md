---
name: encode-session
description: "Runs a structured learning pass on the current chat session: encode reusable insights to the knowledge tree / reasoning bank / guardrails / patterns / experience archive; file Maintain goals for inline completions; re-probe blockers our work may have falsified; surface new aspirations / goals / forge gaps; propose /verify-learning checks for framework changes; check meta-strategy and Self for evolution signals. Use only when the user explicitly types /encode-session or says 'encode this chat session' — does NOT auto-fire on conversational close-out language. Hybrid: user-invocable AND agent-callable."
user-invocable: true
triggers:
  - "/encode-session"
  - "encode this chat session"
tools_used: [Bash, Read, Edit, Write, Grep, Glob]
conventions: [aspirations, tree-retrieval, reasoning-guardrails, spark-questions, experience, goal-schemas, learning-routing]
minimum_mode: assistant
revision_id: "skill-bootstrap-encode-session-8bee4d"
previous_revision_id: null
---

# /encode-session — Session Learning Consolidation

The chat-context analogue of the autonomous loop's Phase 6.5 (`/aspirations-spark`)
and Phase 8 (`/aspirations-state-update`): runs the same structured learning
lanes, but on the just-completed chat session rather than a single goal execution.

**Why this exists**: in assistant mode the autonomous loop is not running, so the
post-goal sparks and state-update lanes never fire. Without a deliberate trigger,
chat-mode learning is lost — files get edited, the user moves on, and no encoding
happens. /encode-session is that deliberate trigger.

This skill is intentionally a **thin orchestrator**: it reuses the same scripts
and same protocol blocks as `/aspirations-spark` Phase 6.5, just adapted for
conversation input rather than goal-record input. The two skills must evolve
together — when one's encoding logic changes, the other should mirror it.

## JSON Construction Policy (MANDATORY)

Every encoding sub-lane below invokes an `*-add.sh` script that accepts JSON
on stdin. Build payloads **inline** — do NOT materialize them to disk first:

```
printf '%s' '{"title":"...","type":"success",...}' \
  | bash core/scripts/reasoning-bank-add.sh
```

This applies uniformly to `reasoning-bank-add.sh`, `guardrails-add.sh`,
`aspirations-add-goal.sh`, `experience-add.sh`, and every other encoding
entry point.

**If a payload is too complex to inline** (rare — encoding records are
almost always < 2 KB), the only sanctioned scratch home is
`agents/<name>/temp/scratch/<SID>/` (see
`core/config/conventions/temp-store.md`). Two prohibitions:

- **NEVER `PROJECT_ROOT/.scratch-encode-session/`** or any other
  invented top-level dir at the repo root. The L1 hook only governs
  Write/Edit, so a `mkdir` + heredoc via Bash bypasses it silently —
  the prohibition lives at the SKILL.md layer to close that gap.
- **Always delete scratch at end-of-skill** in the same turn that
  applies the encodings. Orphan staging files are cruft even when the
  encodings landed successfully.
  **EXCEPT a receipted dir** — keep it, say so:
  `bash core/scripts/receipted-dir.sh <dir>` exits 0 keep, 1 delete, 2 keep.
  Move a kept one to `agents/<name>/temp/` (its purge spares receipted
  dirs); scratch idle 14 days is reclaimed (lane S, `temp-store.md`). guard-6001.

# Rationale (WHY this policy, and this skill's other incidents): core/config/rationale/encode-session.md

## Sub-commands

```
/encode-session              — Full pass (Lanes 1-7)
/encode-session --quick      — Encoding lanes only (Lanes 1, 2, 3)
                               Skips Discovery, Verify-Learning, Meta, Self lanes
/encode-session --quick --at-stop
                             — /stop --save, a chat session's last turn (At-Stop Mode)
/encode-session --relay      — Worker-Body mode (/stop's worker branch): Lane 1 + 4.1
                               judgment, every output to this Body's WM capture lanes.
                               Writes no shared store, files nothing, commits nothing
```

## Relay Mode (`--relay`, worker Body)

`/stop`'s worker branch runs this as its step 3. A worker that writes the shared
stores is an Nth reducer, so `--relay` keeps every lane's JUDGMENT and writes each
output to this Body's WM capture lanes instead.
- **Runs:** Phase 0; Phase 1, where step 2 reads the Body WM; Lane 1.0; and the
  judgment of 1.1-1.5 and 4.1.
- **Skips:** 1.6, Lanes 2-3, 4.2-7 and Final.5.

Before the first write, Read `core/config/conventions/worker-relay.md`. It gives
the lane each output goes to, the entry shape and the summary line.

## At-Stop Mode (`--quick --at-stop`, a chat session's last turn)

`/stop --save` runs this inside the host's stop reserve (600 s), so it keeps the save
and no more; why each cut: the rationale file. No one reads a proposal after this
turn, so Lane 1.1 creates what it would propose.
- **Runs:** Phase 0; Phase 1; Lanes 1.0 and 1.1 for at most two topics, the most
  used first (two nodes created or edited in all); Phase Final's read-back
  and summary; Final.5 steps 1-2 only where `git remote get-url origin` succeeds (a
  vessel's workspace has no git remote); Final.5 step 3 once, with no repair.
- **Skips:** the Freshness Sweep, 1.2-1.6 and Lanes 2-7.
  A member's words may become a tree note or an experience row, never a guardrail,
  a reasoning-bank entry or a goal.
- **The experience row is /stop's:** its step 1.5 b writes it before this skill loads,
  because a compaction right after the load can leave the turn without this file's text
  (measured on a hosted run, 2026-11-30), so Lane 1.5 does not run here.

## Phase 0: Load Conventions

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Phase 1: Establish Session Context

The skill operates on the current conversation. The LLM uses its in-context
conversation memory PLUS fresh state probes to identify what changed during this
session — never reconstructed from prior-session memory (per
`.claude/rules/verify-before-assuming.md` Positive File-State Claims).

```
1. Bash: bash core/scripts/session-scope-probe.sh
   # git status / log / diff --stat, `git stash list`, the own-cloud mirror
   # check and the aspirations summary in one call. Its exit code is the mirror
   # check's and is the gate (guard-399): 1 WEDGED → repair BEFORE Lane 1 writes
   # more edits into a frozen file; 2 = blind, not clean (guard-1947); 3
   # PULL-FAILING → leave the listed paths unedited until they pull. git sees
   # nothing under world/ or meta/ (g-115-3392), so an empty status never
   # short-circuits step 4. A flagged untracked test with no implementation is
   # the fingerprint of stashed work (g-115-6265, guard-3796): `git stash apply`,
   # never `git apply`. The reasons are in the script's docstring.
2. Read agents/<agent>/session/working-memory.yaml
3. The aspirations summary is in step 1's output.
4. Identify scope from in-context conversation memory:
   - Which files were edited / created / deleted this session?
   - What domain topics were discussed?
   - What problems were diagnosed and resolved?
   - What inline fixes happened that bypassed the goal pipeline?

5. Triage:
   IF the chat session was purely Q&A (no writes, no diagnostics, no state
   changes, and no research: an answer found by a web search or fetch, or by a
   codebase search, is NOT pure Q&A, because what it found is what this pass
   keeps; /respond Step 4.5 queues it as knowledge_debt for Lane 1.6):
     Print: "encode-session: pure Q&A session — nothing substantive to encode."
     SKIP to Phase Final and emit empty summary.
     (Do NOT generate spurious encodings just to fill a checklist.)
```

## Lane 1: Encoding (Knowledge Tree, Reasoning Bank, Guardrails, Patterns, Experience)

Same protocol as `/aspirations-spark` Phase 6.5 (Operational Gotcha
Auto-Detection + reasoning bank + guardrails). Reuses the same scripts.
Routing decisions follow `core/config/conventions/learning-routing.md`.

The shared mechanics (encoding-gate scoring, curator gate, tree-write
steps, cross-agent coordination, knowledge-debt consumption, chunked
encoding) live in `core/config/encoding-protocol-digest.md` (E16). This
skill is the chat-mode consumer of that digest; `aspirations-state-update`
Step 8 is the autonomous-mode consumer. **Edit the digest BEFORE editing
Lane 1 — drift between the two skills is what the digest exists to prevent.**

### 1.0 Pre-Encoding Retrieval (G13 / R16)

Before any sub-lane fires, pull a unified retrieval snapshot per encoding
topic. `tree-find-node` (substring-only) and `reasoning-bank-read --category`
(unfiltered category dump) are weaker than `retrieve.sh` — they miss entries
filed under sibling categories AND can't TF-IDF-rank within a category.
Per `.claude/rules/retrieve-before-deciding.md` decision point 5 ("adding a
new aspiration") — encoding writes are the same shape: dedup decisions on
new artifacts.

```
For each distinct topic the session produced encodable content for (WITH
--at-stop, only the at most two topics Lane 1.1 will write):
  Bash: retrieve.sh --category "{topic}" --depth medium --read-only --quiet

  Stash the returned JSON for this topic as encoding_snapshot[{topic}] —
  the sub-lanes below consult this snapshot before falling back to
  narrower tools:
    - 1.1 (tree): consult encoding_snapshot.tree_nodes for the matching
      leaf BEFORE running tree-find-node.sh (which is substring-only and
      misses semantic matches)
    - 1.2 (RB): consult encoding_snapshot.reasoning_bank for semantic
      overlap BEFORE running reasoning-bank-read.sh --category. Engine
      details: retrieve.sh filters by `_entry_matches` (strict category +
      token-overlap fallback) and sorts by utility score, capping at
      SUPPLEMENTARY_CAPS[medium]=40. The category-read returns ALL
      entries in the exact category, unranked — useful as fallback when
      the topic does NOT match a category cleanly, but worse for dedup
      precision when it does.
    - 1.3 (guardrails): consult encoding_snapshot.guardrails BEFORE
      running guardrails-read.sh --category. Same filter+sort+cap as RB.
    - 1.4 (patterns): consult encoding_snapshot.pattern_signatures
    - 1.5 (experience): consult encoding_snapshot.experiences

  --read-only flag prevents this snapshot from bumping retrieval counters
  during a chat-mode session (which would distort utility_ratio for the
  topic; encoding-time consultation is not a "real" retrieval signal).

  Fail-open: if retrieve.sh errors, log and fall back to the narrower
  per-sub-lane probes below. Encoding must not block on a snapshot error.
```

### 1.1 Knowledge Tree

```
For each domain topic discussed with substantive new content (WITH --at-stop, at
most two, the most used first: one node each, edited or created):
  IF encoding_snapshot[{topic}].tree_nodes has a leaf match (Lane 1.0):
    Use that node; skip tree-find-node.sh
  ELSE:
    Bash: tree-find-node.sh --text "<topic>" --leaf-only --top 1
  IF a node exists AND content is genuinely new (not already covered):
    Read the node file
    Edit the node — append to "Key Insights" or relevant section
    Update front matter: last_updated = today, and the trigger in BLOCK form:
                          last_update_trigger:
                            type: encode-session
    # BLOCK form: never a bare string, never the one-line {type: ...} dict.
    # T21 (tree-front-matter-sync.py) REFUSES a string trigger, and only a
    # block-form trigger gets `session: <SID>`, the key tree-edit-since.py
    # attributes by. If the node already carries a string or one-line trigger,
    # replace it in the same Edit. Lane 1.6's debt-reconciliation trigger takes
    # the same form. No explicit tree-update.sh --set last_updated call: the
    # PostToolUse hook (T21) bumps the .md and _tree.yaml. Why: the rationale file.
    Print: ENCODED tree:<node.key> — "<one-line of what was added>"
  IF no node exists for a substantive new topic:
    PROPOSE creating it (do NOT auto-create from chat-context — too easy to
    over-encode). Print proposal: parent, key, summary.
    WITH --at-stop, CREATE it instead: the session ends with this turn, so a
    proposal would reach no one. Each goes under the nearest node
    tree-find-node.sh returned, its findings and their sources
    as the markdown on stdin (`--help`):
      Bash: bash core/scripts/tree-add-child-node.sh --parent <key> --key <child-key> --summary '<line>' --poignancy <1-10>
    Print: ENCODED tree:<child-key> (created at stop)

THEN (skipped --at-stop) — Tree Freshness Sweep: keep EXISTING nodes truthful
(digest Section C2, which holds the four checks and their rules). Over (a)
every node Lane 1.0 retrieved and (b) the catalog nodes of any subsystem where
this session ran a MAJOR OPERATION (promotion, plant, migration, incident,
measurement campaign):
  Bash: tree-freshness-scan.sh --node <key> [--node ...] [--subsystem "<text>"]
  Then C2's checks: 1 reconcile each listed claim this session COMPLETED or
  OVERTOOK (rewrite in place, evidence only); 2 correct a contradicted
  sentence WHERE IT STANDS (guard-1710); 3 append a dated addendum where the
  node keeps them; 4 bolster a node that lacked the warning (HAD it but wasn't
  retrieved → Lane 4.2). After a 1 or 2 fix, repair the summary per C2's
  "TWO surfaces" (guard-3886).
  Print per action: RECONCILED|CORRECTED|ADDENDUM|BOLSTERED tree:<key>
```

### 1.2 Reasoning Bank (skipped --at-stop)

```
For each diagnostic insight, heuristic, or causal pattern that emerged:
  IF encoding_snapshot[{topic}].reasoning_bank has entries (Lane 1.0):
    Use the utility-ranked snapshot list; skip the category dump
  ELSE:
    Bash: lesson-dedup-probe.sh --subject "<insight>" --mechanism "<how it fails>"
  IF semantic overlap with an existing entry:
    Bash: reasoning-bank-increment.sh <id> utilization.times_helpful
    Print: STRENGTHENED rb:<id>
  ELIF contradicts an existing entry:
    Bash: reasoning-bank-update-field.sh <id> status retired
    Bash: reasoning-bank-add.sh with new entry (supersedes)
    Print: SUPERSEDED rb:<old-id> → rb:<new-id>
  ELSE:
    # `id` is auto-allocated by reasoning-bank-add.sh inside the file lock.
    # Omit `id` from the JSON; capture the assigned id from the printed
    # record's `id` field (stdout is the full record JSON). The previous
    # "look up max + 1" recipe was racy under concurrent agent writes.
    Bash: reasoning-bank-add.sh
      title: <concise>
      type: success | failure
      category: <topic-category>
      content: the insight
      applies_to: <any|framework|domain|specific>  # REQUIRED. any=cross-cutting methodology; framework=this framework's skills/scripts/gates; domain=this agent's deployment domain (its specific services, products, integrations); specific=single-incident
      when_to_use: {conditions: ["when this insight applies"], category: ""}  # this shape, never a bare string
      source_goal: <id of the Lane 2 Maintain goal that bundled this session, e.g. g-NNN-NN>
      tags: ["chat-derived"]
    Print: ENCODED rb:<id from stdout> — "<title>"
```

### 1.3 Guardrails (Operational Gotcha Auto-Detection; skipped --at-stop)

Apply the same structural keyword triggers as aspirations-spark Phase 6.5 to
the conversation transcript:

PLACEMENT CHECK (before creating a guardrail in `.claude/rules/`): verify the
rule is domain-agnostic. Domain-specific operational rules (specific
endpoints, service names, product workflows) belong in `world/conventions/`
or as a `domain`-scoped guardrail entry, NOT in a core rule file. Core rules
must remain domain-agnostic per `.claude/rules/domain-free-examples.md`.

```
Signals (scan in-context conversation):
  error_then_fix:    (error|exception|traceback|failed|refused|permission denied|not found)
                     AND (fixed by|resolved by|workaround|solution|the fix|root cause|turned out)
  explicit_gotcha:   (must use|always use|never use|don't forget|gotcha|caveat|pitfall|footgun)
  environment_issue: (environment|env var|export|path|config|permission|port|firewall)
                     AND (issue|problem|wrong|missing|incorrect|unexpected)

For each signal hit:
  IF lesson is prescriptive (always|never|must|do not):
    IF encoding_snapshot[{topic}].guardrails has entries (Lane 1.0):
      Use the utility-ranked snapshot list; skip the category dump
    ELSE:
      Bash: lesson-dedup-probe.sh --subject "<lesson>" --mechanism "<how it fails>"
    IF semantic overlap: guardrails-increment.sh <id> utilization.times_active
    ELSE:
      # Omit `id`: guardrails-add.sh allocates it under the file lock (stdout).
      Bash: guardrails-add.sh
        rule: the prescriptive lesson
        category: <category>
        trigger_condition: when this gotcha applies
        source: <id of the Lane 2 Maintain goal that bundled this session, e.g. g-NNN-NN>
        tags: ["ops-gotcha", "chat-derived"]
      Print: ENCODED guard:<id from stdout> — "<rule first 60 chars>"
  ELSE (diagnostic):
    Same path as 1.2, with tags ["ops-gotcha", "chat-derived"]
```

### 1.4 Pattern Signatures (skipped --at-stop)

```
IF the conversation reveals a recurring procedure shape (multi-step pattern
that has shown up across goals or invocations):
  IF encoding_snapshot[{topic}].pattern_signatures has entries (Lane 1.0):
    Use the utility-ranked snapshot list; skip the category dump
  ELSE:
    Bash: pattern-signatures-read.sh --active --category <category>   # exit 1: the read failed; say so, propose nothing
  IF no matching signature, nor one in --summary: PROPOSE adding (do not auto-create — pattern
    signatures are high-value, low-volume; surfaces best with user input).
  Print: PATTERN CANDIDATE: <description>
ELSE: SKIP silently.
```

### 1.5 Experience Archive (skipped --at-stop: /stop step 1.5 b keeps the row)

```
IF the conversation contained substantial work (debugging, multi-file design,
non-trivial diagnosis) that future readers would benefit from re-reading:
  experience_id = "exp-encode-session-<YYYY-MM-DD>-<slug>"
  Write agents/<agent>/experience/<experience_id>.md with front matter carrying
  `type: chat_session`, `category: <topic-category>` and, when the work served a
  goal, `goal_id: <g-id>`, the one-line summary as its first heading, and then:
    - Conversation summary
    - Decisions made and rationale
    - Verbatim evidence excerpts that drove decisions
  (On a box without the claim the row is built from that front matter and
  heading alone: NO_CLAIM BRANCH below.)

  Bash: echo '<experience-json>' | bash core/scripts/experience-add.sh
    id: "<experience_id>"        # REQUIRED — same slug as the .md above
    type: "chat_session"
    category: "<topic-category>" # REQUIRED — omitting it fails validation
    content_path: "agents/<agent>/experience/<experience_id>.md"  # REQUIRED
    summary: <one-line>
    tree_nodes_related: <nodes touched in 1.1, or holding that research>
    tags: ["chat-derived", ...]
    # ALL FIVE of id/type/category/content_path/summary are REQUIRED, and a
    # validation failure is EASY TO MISS (g-115-2847): the error object
    # parses as JSON, so reading `.id` off it yields None and "ENCODED
    # experience: None" prints while NOTHING was written. ALWAYS confirm
    # before reporting:
    #   Bash: grep -c "<experience_id>" agents/<agent>/experience.jsonl → 1
    # verbatim_anchors elements must be {"key","content"} OBJECTS, never bare
    # strings. The JSON `type` must be a schema value — "chat_session" for
    # chat-mode (vs goal_execution = single-goal trace, user_interaction =
    # Q&A); full type list + schema in the experience convention (loaded via
    # front matter). The .md front matter type is free-form; the JSON is not.
  Print: ENCODED experience:<experience_id>  (only after the grep confirms 1)

  NO_CLAIM BRANCH (g-115-10122): the add returned {"error":"no_claim"}, grep → 0.
  experience.jsonl is an AGENT-DIR store: on an own-cloud world only the box
  holding the agent's live runner claim may write it. The refusal is
  STRUCTURAL ("NO retry or refresh can EVER succeed from here"): NEVER retry
  the add, never refresh-and-retry, and do no more than keep the .md: Phase
  Final.5 commits and pushes it, and the claim holder registers it itself. The
  holder's iteration-push runs experience-reconcile.py --post-merge after every
  integrate and adds a row for each experience .md git added since its
  watermark (core/config/conventions/experience.md, "Registering a Relayed
  Record", g-115-11292). So file NO relay goal and run NO add on the holder's
  box: a later add for the same id is refused 409 duplicate_id, and a relay goal
  sits pending after its row exists (rb-101613: g-115-15158, filed 2026-11-17;
  g-378-19052, filed 2026-12-17 and still pending on 2026-12-21 while its row
  read reconciled_by experience-reconcile.py). The row carries only what the
  .md's front matter and first heading give it, so get those right before the
  push. Name the holder with `bash core/scripts/runner-claim.sh status`; when it
  names no live holder, report the row as WAITING, because a holder that starts
  later seeds its watermark at its own HEAD and never examines this file
  (experience.md: a manual experience-reconcile.py --apply sweep registers it).
  Confirm later with `bash core/scripts/experience-read.sh --id <experience_id>`
  (empty until the holder has integrated the push).
  Print: RELAYED experience:<experience_id> (registered by <holder> after the push)

  World-store lanes (tree, reasoning bank, guardrails, patterns, world goals,
  board) are NOT fenced: continue the pass. One refused agent-dir write never
  aborts encoding.
  This skill's OTHER agent-dir writes (checked 2026-09-28, g-115-10122):
    - wm-set / wm-append (1.6 knowledge_debt write-back, 4.3 micro_hypotheses,
      Return Protocol assistant_turn_count) and 1.6's execution-diary append
      are raw LOCAL writes: never refused (rc 0), and never pushed from a
      non-holder box (the sync sweep pushes only agent dirs this box holds).
      Harmless for the turn counter. For 1.6 it means nothing was resolved FOR
      THE AGENT, so report that sweep as LOCAL-ONLY, not resolved.
    - Lane 2 filing with --source agent is fenced exactly like the add: file
      it --source world with intended_agent set instead.
    - self.md (Lane 7) and the experience .md travel by git (Phase Final.5).
ELSE (pure Q&A, trivial chat): SKIP.
```

### 1.6 Knowledge-Debt Sweep, Lane 2 and Lane 3 (skipped --at-stop and --relay)

Read `core/config/encode-session-lanes/maintenance.md` and run its three lanes in order: 1.6 Knowledge-Debt Sweep, Lane 2 Out-of-Cycle Work (Maintain), Lane 3 Unblock Re-probe.

## Lane 4: Work Discovery (skipped in --quick mode)

Apply the sq-013 / sq-002 / sq-c07 / sq-008 lenses to the chat session.

### 4.1 New Work (sq-013 lens)

```
Did the conversation reveal actionable work not yet tracked?
For each:
  classification = requirement | dependency | follow-up | fix | capability_gap | opportunity
  # PRIORITY IS DERIVED FROM CLASSIFICATION — never chosen on felt urgency.
  # Field incident 2026-08-26 (a client deployment): a day-old deployment filed a
  # capability_gap as HIGH with a hedge-word title; MEDIUM was the mapped
  # value. (Cognitive-primitive prefix goals map per CLAUDE.md "Cognitive
  # Primitives": Unblock=HIGH, Investigate/Idea/Maintain=MEDIUM.)
  priority = HIGH (fix/dependency/requirement) | MEDIUM (follow-up/capability_gap) | LOW (opportunity)
  # TITLE BAR: the title states the concrete deliverable. Hedge/filler
  # adjectives ("robust", "potentially", "comprehensive", "improved") are
  # barred unless the description carries concrete verification criteria.
  target_asp = current focus / matching category / new aspiration
  # origin_signal is gate-required. Pick by classification (use the prefix
  # form with a short tag, e.g. "idea:tree-decompose-helper"):
  #   requirement | dependency | fix → "unblock:<tag>" or "maintain:<tag>"
  #   follow-up   | capability_gap   → "investigate:<tag>" or "idea:<tag>"
  #   opportunity                    → "idea:<tag>"
  # JSON is read from STDIN (see Lane 2 comment).
  echo '{"title":"<concise>","description":"<what + why>","status":"pending",
     "priority":"<priority>","category":"<category>","participants":["agent"],
     "discovered_by":"encode-session-<YYYY-MM-DD>",
     "discovery_type":"<classification>",
     "origin_signal":"<see comment above>"}' \
    | bash core/scripts/aspirations-add-goal.sh --source <source> <target-asp>
  Print: FILED <classification> g-NNN-NN — "<title>"
```

### 4.2 to 4.4 and Lanes 5 to 7 (full pass only)

Read `core/config/encode-session-lanes/full-pass.md` and run, in order: 4.2 Blind Spots, 4.3 Inherited Assumptions, 4.4 Forge Gaps, Lane 5 Verify-Learning Maintenance, Lane 6 Meta-Strategy Check, Lane 7 Self-Evolution.

## Phase Final: Summary

**Read-back (runs before any ENCODED claim is summarised; g-115-8029).** Lane 1 can
print `ENCODED tree:<key>` for an edit that an own-cloud merge refusal froze on this box
(guard-4778, rb-9443). Gate the claim on the script, not on this prose:

```
Bash: bash core/scripts/encode-readback.sh
```

rc 0 = every node this session encoded reads in sync (or none was encoded). rc 3 = a node
is DRIFTED after a re-probe: do NOT report it as ENCODED; list it under Proposals with the
repair (diff store vs local first, then guard-4778 / rb-9443). rc 4 = a node could not be
verified: report it as unverified, never as encoded. Tree-only, as Lane 5's `--list` is.

**Root-cruft check (runs first — feeds the Proposals block).** The L1 hook
governs only Write/Edit; Bash mkdir/heredoc/redirects create repo-root files
invisibly. From Phase 1's `git status --short`: any top-level
untracked file (`?? <name>` with no slash) matching session-temp shapes
(temp*, tmp*, scratch*, list_*, *ground_truth*) — or any root file this
session itself created — gets ONE Proposals entry naming the files, the
sanctioned homes (`agents/<agent>/temp/` for lifecycle files,
`agents/<agent>/temp/scratch/<SID>/` for scratch —
`.claude/rules/no-scratchpad.md`), and the proposed move/delete. PROPOSE
ONLY — never auto-delete (`archive-before-delete.md`; the user may want one
kept).

```
═══ ENCODE-SESSION COMPLETE ═══════════════════════
Lane 1 (Encoding):       <N> tree updates (<N> reconciled / <N> corrected /
                         <N> addenda / <N> bolstered — the C2 freshness sweep),
                         <N> rb entries, <N> guardrails, <N> pattern candidates,
                         <N> experiences, <N> debt resolved (<N> auto, <N>
                         inline, <N> carried, <N> dropped)
Lane 2 (Maintain):       <N> goals filed
Lane 3 (Unblocks):       <N> defer reasons cleared
Lane 4 (Discovery):      <N> work goals filed, <N> blind spots, <N> assumptions, <N> forge gaps
Lane 5 (Verify-Learn.):  <N> check candidates filed (sq-018)
Lane 6 (Meta):           <N> meta proposals
Lane 7 (Self):           <evolution-classification or "no change">

Proposals (genuinely-open items only — see reconciliation rule below):
  <for each: DEFER-REASON + MECHANISM=PROBED|INFERRED — the stated reason,
   then the exact tool call needed to accept>
═══════════════════════════════════════════════════
```

**The Proposals block lists only genuinely-open items.** Before printing it,
reconcile each candidate against this run's OWN action lines: anything already
materialized this pass (an ENCODED / RECONCILED / CORRECTED / FILED /
FORGE GAP line above) is an action, not a proposal — a proposals entry
contradicting the run's own output is itself the defect. Every surviving proposal carries its
deferral reason (needs user OK / over-encode risk / machinery unavailable)
alongside the MECHANISM mark below.

**Mark every proposal's stated MECHANISM as PROBED or INFERRED.** A proposal
carries two separable claims: the ACTION and the MECHANISM justifying it.
The mechanism is a factual assertion about how the system behaves — it can
be FALSE while the action is still right, so it needs evidence in its own
right. If it was not probed this session, write `INFERRED` and name the one
probe that would settle it; never present an unprobed mechanism in the same
voice as a measured one. Canonical incident + relation to
communication-clarity rule 6:
`core/config/rationale/proposal-mechanism-marking.md`.

The terminal Bash call (per Return Protocol below) also resets the
`assistant_turn_count` working-memory slot — see Return Protocol for the
exact command. `/respond` Step 7.6 nudges at every 10th turn of that counter, and
this pass is the flush the nudge asks for.

### Phase Final.5: Session-Close Commit (g-115-6126)

Runs AFTER the summary block and proposals, BEFORE the Return Protocol
terminal call. It is the chat-mode analogue of the loop's iteration-close
commit: nothing else commits an assistant-mode edit. Run it unconditionally. Its
steps: 1 commit, 2 publish, 3 read back. With --at-stop, run steps 1-2 only where
`git remote get-url origin` succeeds, and step 3 once, with no repair: name in the summary what it lists.

```
Bash: bash core/scripts/session-close-flush.sh --goal-id encode-session --title "session-close learning flush" [--at-stop]   # publishes via session-close-push.sh
# runs iteration-commit.sh (--outcome deep --session-sid $MIND_SID: THIS session's churn only,
# g-115-11148), then session-close-push.sh --commit <its sha> (only this session's commit,
# g-115-15166; no --commit when nothing was committed), then mirror-integrity-check.sh.
# --at-stop does what the paragraph above says. Never blocks the terminal call.
# --trailer "<line>": when this session was told to end commit messages with an
# attribution line, pass it; it reaches iteration-commit.sh (g-378-19406).
# WHY: core/config/rationale/session-close-push.md and core/config/rationale/encode-session.md
```

Read its lines:
- **commit `left out`:** a listed path that IS yours (a deletion, a command-made edit outside core/
  and .claude/): check `git diff -- <path>` shows only your change, then commit it by pathspec.
- **readback rc 1 (DRIFT or WEDGED):** check WHOSE each named node is before repairing; the list also
  carries every UNSTAMPED node edited since the session start. A node is yours only if
  `grep -m1 -E '^\s*session:' <node>` prints this $MIND_SID. Yours → an "ENCODED tree:<key>" line
  above was FALSE: repair now (rb-9443 recipe), re-run until OK, and say so in the summary
  (--at-stop: no repair, name it). Unstamped or another SID → someone else's stuck edit: file it in the MirrorWedgeProbe
  shape (g-115-11189) and say so.
- **rc 2 (blind)** is not clean. **rc 3 (PULL-FAILING)** is not a failed encoding: name the listed
  paths in the summary and leave them unedited until they pull (g-115-11323).

**MIRROR ASYMMETRY — do NOT copy this step to `/aspirations-spark`**, nor Phase 1
step 1b, nor the Lane 1.5 NO_CLAIM BRANCH: the loop already commits, pushes and
probes for wedges on its own path, so a mirror would double-commit every iteration.
# Rationale (WHY Final.5 exists and is not mirrored): core/config/rationale/encode-session.md

## Chaining

- **Called by**: User (`/encode-session`); agent (rare — only at end of complex
  chat-mode work-blocks); `/stop`'s worker branch with `--relay` (step 3);
  `/stop`'s IDLE branch with `--quick --at-stop` when the line carries `--save`. NOT
  called by `/aspirations` loop directly — that path uses `/aspirations-spark` per goal.
- **Calls**: `tree-update.sh`, `tree-find-node.sh`, `reasoning-bank-add.sh`,
  `reasoning-bank-increment.sh`, `reasoning-bank-update-field.sh`,
  `guardrails-add.sh`, `guardrails-increment.sh`, `experience-add.sh`,
  `aspirations-add-goal.sh`, `aspirations-update-goal.sh`,
  `pattern-signatures-read.sh`, `spark-questions-increment.sh`,
  `meta-set.sh`, `meta-log-append.sh`, `wm-append.sh`,
  `curriculum-contract-check.sh`, `git status / diff / log`,
  `session-close-flush.sh` (runs `iteration-commit.sh` + `session-close-push.sh` +
  `mirror-integrity-check.sh`: Phase Final.5 session-close commit — g-115-6126).
- **Modifies**: `world/knowledge/tree/`, `world/reasoning-bank.jsonl`,
  `world/guardrails.jsonl`, `world/aspirations.jsonl`,
  `agents/<agent>/aspirations.jsonl`, `agents/<agent>/experience/`,
  `agents/<agent>/experience.jsonl`, `agents/<agent>/self.md` (sq-012 only),
  `meta/skill-gaps.yaml` (forge gap), `meta/meta-log.jsonl` (meta-spark log).
- **Does NOT modify**: agent-state, agent-mode, persona-active, session-state files,
  `verify-learning/SKILL.md` (proposes checks via Maintain goals; user accepts).

## Concurrency Note

In observer sessions (alongside a RUNNING autonomous loop), this skill writes to
shared world stores AND to per-agent working memory. Prefer running
`/encode-session` only after `/stop`, or accept that concurrent writes to
`world/aspirations.jsonl`, `world/reasoning-bank.jsonl`,
`world/guardrails.jsonl`, AND `agents/<agent>/session/working-memory.yaml`
(via Lane 1.6 knowledge_debt sweep) may collide with the autonomous loop's
writes. The framework's lockfiles handle ordering, but the LLM may briefly
see "file is locked" retries — that's expected, not a failure.

Lane 1.6's write-back is refused with rc 9 when a concurrent `wm-append
knowledge_debt` lands between its read and its write: follow the digest's retry
(why: `core/config/rationale/encode-session.md`).

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
The terminal action combines the E4 counter reset with the summary echo in a
single Bash call (avoids two trailing Bashes; the reset MUST happen — see
"After the summary block" note above — and the echo provides the terminal
tool call the protocol requires):

```
Bash: echo "0" | bash core/scripts/wm-set.sh assistant_turn_count && echo "encode-session complete"
```
