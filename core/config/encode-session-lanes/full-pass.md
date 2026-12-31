# /encode-session: Lanes 4.2 to 4.4 and Lanes 5 to 7

Read by `.claude/skills/encode-session/SKILL.md` on the full pass only; `--quick`, `--at-stop` and `--relay` skip it. Lane, Phase and Step numbers, and "above" or "below", refer to that skill, from which this text moved verbatim (LLM-reduction item 63), so the passes that skip these lanes no longer load them.

### 4.2 Blind Spots (sq-002 lens)

```
Did the user surface something the agent didn't know — and SHOULD have known
from existing knowledge?
For each:
  Bash: tree-find-node.sh --text "<topic>" --top 3
  IF knowledge present in tree but agent didn't retrieve it:
    Print: BLIND SPOT (retrieval miss): <topic> exists at <node-key> but was
           not consulted. Candidate guardrail: "before answering about X,
           retrieve.sh --category Y".
  ELIF knowledge absent:
    Print: BLIND SPOT (knowledge gap): <topic> not in tree. Candidate tree
           node: <proposed-key>.
```

### 4.3 Inherited Assumptions (sq-c07 lens)

```
Did the chat reveal an assumption the agent applied without verifying?
For each:
  Same handler as aspirations-spark sq-c07: reasoning-bank-add.sh with tags
  ["first-principles", "inherited-assumption"], type: failure.
  IF the assumption was UNTESTED AND the work succeeded:
    echo '{"claim":"...","confidence":0.40,...}' | wm-append.sh micro_hypotheses
  Print: ASSUMPTION SURFACED rb:<id>
```

### 4.4 Forge Gaps (sq-008 lens)

```
Did the chat reveal a manual multi-step procedure that should be a forged skill?
IF yes:
  Bash: echo '{"find":"<procedure name + steps>"}' | bash core/scripts/skill-gap-record.sh
  # Judge if a match IS this procedure (guard-3177); the script writes.
  IF gap exists for this procedure:
    Bash: echo '{"gap_id":"<gap-NNN>","encounter":{"date":"<YYYY-MM-DD>","context":"<one line>"},"reason":"<goal-id> encounter"}' | bash core/scripts/skill-gap-record.sh
  ELSE:
    Bash: echo '{"procedure_name":"...","description":"...","estimated_value":"...","type":"<utility|analytical>","encounter":{"date":"<YYYY-MM-DD>","context":"<one line>"},"reason":"<goal-id>"}' | bash core/scripts/skill-gap-record.sh
    # type: REQUIRED (g-115-3131); the script refuses a value outside gap_types.
    # `type` gates the forge developmental bar — absent hands that decision to
    # a default instead of you. Per core/config/skill-gaps.yaml gap_types:
    # utility = mechanizes an ALREADY-DERIVED procedure -> CALIBRATE;
    # analytical = the OUTPUT needs domain-mature judgment -> EXPLOIT (higher
    # bar). Unsure -> `utility`; it IS the default, so stating it costs nothing.
  # The script carries the write protocol (next id from the parsed file, the
  # whole-element append, one retry on a refusal, the exit-code verdict and the
  # read-back by content). Rationale: core/config/rationale/forge-gap-write.md
  # Measured 2026-08-26 (a client deployment): a run reported "1 forge gaps" while
  # skill-gaps.yaml carried no new entry — the claim was printed from the write
  # attempt, not the store (g-115-3177). So print from the script's `verdict`:
  #   registered | incremented → print the FORGE GAP line.
  #   unconfirmed → print the line marked UNCONFIRMED and continue. Do NOT run
  #     the script again: encounter_log is append-only, so the retry succeeds and
  #     duplicates silently (guard-1578). A same-box read is synchronous, so this
  #     is rare; when it happens suspect a cross-box mirror read-through (guard-980).
  #   failed → log the printed stderr, do NOT print the FORGE GAP line. If
  #     present_after_failure is false, file "Investigate: skill-gaps.yaml write
  #     failed — <error>" (HIGH, participants [agent]), then continue (never block
  #     the pass on it).
  #   refused → nothing was written; fix the input it names.
  Print: FORGE GAP <gap-id> — <procedure_name>   [+ " (UNCONFIRMED)" on unconfirmed]
Do NOT auto-forge — that requires curriculum permission and the /forge-skill flow.
```

## Lane 5: Verify-Learning Maintenance — sq-018 lens (skipped in --quick mode)

Did the chat-session changes touch framework files where regressions need a check?

```
5.1. SCOPE
   Bash: bash core/scripts/goal-framework-scope.sh --session
   # Lists the working tree's framework files (vs HEAD plus untracked: core/scripts,
   # core/config, mind_api/src, .claude/skills, .claude/rules, .claude/settings.json)
   # or `FRAMEWORK: none`, then this session's tree nodes (`TREE <path>`, or `TREE:
   # none`). Conventions and other world/ and meta/ files are not covered (why:
   # core/config/rationale/encode-session.md, "Why Lane 5.1 covers tracked files and
   # tree nodes only"). Say "tree nodes"; never "world files".
   Exit 2 or `FRAMEWORK: UNREADABLE`: run `git status --short`, filter it to those
     paths by hand, and read that list in place of the FRAMEWORK lines.
   `TREE: BLIND` or `TREE: UNREADABLE` = NOT CLEAN (guard-1947): scope tree nodes
     from in-context memory.
   # A convention or tree node you remember editing this session counts even when
   # both lists are empty: propose its check anyway (g-115-3392).
   IF `FRAMEWORK: none` AND `TREE: none`:
     Print: "encode-session: no framework files changed, no tree nodes encoded this session — no verify-learning candidates."
     SKIP rest of Lane 5.
   # Anything else (a file, a node, BLIND, UNREADABLE) → continue to 5.2.

5.2. PROPOSE CHECKS
   For each changed framework file, encoded tree node, or new behavior:
     Identify a check that catches the same regression next time:
       - New script invariant   → grep-based check
       - New file expected      → existence check (test -f / test -d)
       - New behavior           → command_check + expected output
       - New convention         → assertion that the documented rule holds
     PROPOSE adding to the check REGISTRY `core/config/verify-learning-checks.jsonl`
     via `bash core/scripts/verify-check-registry.sh add --section <CODE>
     --check '<text>' --why '<rationale>'` (--dry-run first, then `verify`, then
     `show --section <CODE>` and PAGE to your text). NOT inline in SKILL.md.
     # The checks LEFT that file on 2026-08-18 (g-115-6689): inline they hit
     # 1,208,153 B against a 63,515 B skill-injection ceiling, so a run received
     # ~5% plus a truncation marker. A check written inline today is installed,
     # committed, greppable and NEVER RUN (guard-4767).
     # THIS LANE ITSELF SENT READERS THERE until 2026-09-07 — it said "SKILL.md
     # Step 3 (the AUTHORITATIVE CHECK SOURCE)". guard-4767 names the goal-level
     # form of this hazard; a SKILL is the worse form, because it re-issues the
     # stale destination on every run instead of once. Measured that day on this
     # very lane: the dedup grep for "iteration-close" returned 0 against
     # SKILL.md (10,183 B, holds no checks) while the registry holds 97, and a
     # goal was nearly filed on that false zero. A stale SOURCE path fails
     # LOUDLY; a stale DESTINATION fails SILENTLY — the write succeeds.
     Do NOT auto-edit verify-learning/SKILL.md without showing the user the
     diff first — verify-learning is a high-trust file.
     File the proposal as a Maintain-style goal under this world's
     framework-hygiene catch-all (resolve via
     world/conventions/deployment-routing.md — same protocol as Lane 4;
     g-001-195) so it's tracked even if the user doesn't accept inline
     (JSON via STDIN):
       echo '{"title":"Maintain: add verify-learning check for <file>",
          "description":"<what changed, why a check is needed, suggested check form>",
          "status":"pending","priority":"MEDIUM","category":"framework-hygiene",
          "participants":["agent"],
          "origin_signal":"maintain:sq-018-verify-learning"}' \
         | bash core/scripts/aspirations-add-goal.sh --source <world|agent> <catch-all per deployment-routing.md>
     Print: VERIFY-LEARNING CANDIDATE g-NNN-NN — <description>
            Suggested form: Check: <assertion> | Bash: <command> → <expected>
```

## Lane 6: Meta-Strategy Check (skipped in --quick mode)

```
6.1. Did the conversation explicitly improve a meta strategy
     (process-level, not domain-level — e.g., "we should always X before Y")?
     Candidate files:
       meta/goal-selection-strategy.yaml
       meta/reflection-strategy.yaml
       meta/aspiration-generation-strategy.yaml
       meta/encoding-strategy.yaml
       meta/improvement-instructions.md
6.2. PROPOSE the edit (do not auto-write meta files — high-trust).
     Log the meta-spark:
       Bash: echo '{"date":"<today>","event":"meta_spark","insight":"<insight>","source":"encode-session"}' | bash core/scripts/meta-log-append.sh
     Print: META PROPOSAL <file>: <one-line of suggested change>
6.3. IF nothing meta-relevant emerged: SKIP, no output.
```

## Lane 7: Self-Evolution — sq-012 lens (skipped in --quick mode)

Same handler as `/aspirations-spark` sq-012, but on chat-session input.

```
7.1. Read agents/<agent>/self.md
7.2. Did the conversation reveal a refinement, expansion, or course correction
     to the agent's core purpose / role / agent-provisionable actions?
7.3. Bash: curriculum-contract-check.sh --action allow_self_edits
     IF exit code 1: print "Self edit blocked by curriculum stage <stage>"
                     SKIP to 7.5.
7.4. IF 7.2 = YES:
     # AUDIT-MACHINERY GATE (field incident 2026-08-26, a client deployment): a thin
     # day-old deployment declared a MATERIAL change while the evolution audit
     # stream did not exist there — a Material claim with no audit artifact
     # behind it. The honest branch was WEAK/deferred. Probe BEFORE classifying:
     Bash: test -x core/scripts/evolution-complete.sh        # machinery present?
     AND after the self.md Edit: confirm the evolution-prepare hook captured a
     stub — an awaiting_completion record for this revision in
     world/self-evolution.jsonl.
     IF either probe fails (script absent, or no stub captured):
       Do NOT classify COSMETIC or MATERIAL — no audit artifact, no claim.
       Print: SELF SIGNAL (weak) — deferred: audit machinery unavailable
              (<which probe failed>). Signal was: <what 7.2 found>
       File "Idea: revisit deferred self-evolution signal — <the signal>"
       (MEDIUM) so the content survives until the machinery lands, then SKIP
       to 7.5. Do NOT edit self.md on this branch.
     Apply guard-380 classification:
     # Both `last_updated` and `last_update_trigger` MUST be set in the SAME
     # Edit so the audit trail stays accurate. Mirror sites that MUST stay
     # in sync: core/config/spark-handlers/sq-012.md (sq-012 handler), respond/SKILL.md
     # (user-correction directive), felt-sense-checkin/SKILL.md (Material
     # lane). After Phase 7b collapse, this site no longer has a manual
     # forged-notification invocation — evolution-complete.py (Phase 5) handles
     # decisions-board posting AND user email for material self edits automatically.
     - COSMETIC change (wording, typo, formatting only):
         Edit agents/<agent>/self.md — update body AND front matter:
           last_updated: <today (YYYY-MM-DD)>
           last_update_trigger: self_evolution
         # The Phase 2 hooks (evolution-prepare -> evolution-record) captured the
         # Edit as a self-evolution.jsonl stub with status=awaiting_completion.
         # Finalize via the canonical primitive (cosmetic edits auto-skip email):
         Bash: bash core/scripts/evolution-complete.sh \
             --latest-stub agent_self \
             --reasoning "<>=80-char rationale citing encode-session cosmetic signal>" \
             --signal-source encode-session \
             --signal-evidence '[{"type":"encode_session_lane","id":"lane-7","outcome":"cosmetic"}]'
         Print: SELF EVOLUTION (cosmetic, audit artifact: <revision-id>) — <one-line summary>
     - MATERIAL change (new/removed drive, principle, role,
       agent-provisionable action, or multi-paragraph rewrite):
         Edit agents/<agent>/self.md — update body AND front matter:
           last_updated: <today (YYYY-MM-DD)>
           last_update_trigger: self_evolution
         # The Phase 2 hooks (evolution-prepare -> evolution-record) captured the
         # Edit as a self-evolution.jsonl stub with status=awaiting_completion.
         # Finalize via the canonical primitive (Phase 5 auto-posts decisions board
         # AND auto-emails user for material self edits — no manual forged-skill
         # invocation needed here; see bible §2.4.3 — 4 mirror sites collapsed
         # in Phase 7b):
         Bash: bash core/scripts/evolution-complete.sh \
             --latest-stub agent_self \
             --reasoning "<>=80-char rationale citing the encode-session signal source — sq-012, ABC drift, fresh-eyes pattern, etc — that prompted this material Self change>" \
             --signal-source encode-session \
             --signal-evidence '[{"type":"encode_session_lane","id":"lane-7","outcome":"material-applied"}]'
         Print: SELF EVOLUTION (material, audit artifact: <revision-id> +
                decisions-board post + user email per evolution-complete.sh
                Phase 5) — <summary>
         # No named artifact = no Material claim. If evolution-complete.sh
         # errored, fall back to the WEAK-branch wording of the gate above.
     - WEAK / uncertain signal:
         Print: SELF SIGNAL (weak) — deferred to /reflect-on-self
         Do NOT edit self.md.
7.5. Bash: spark-questions-increment.sh sq-012 sparks_generated
     # Unconditional — mirrors aspirations-spark sq-012 step 4. The metric
     # counts spark-question FIRINGS (every time the lane is considered),
     # not Self-changes. Increment fires whether 7.2 was YES/NO, whether
     # curriculum blocked in 7.3, or whether 7.4 produced a branch. Do NOT
     # gate this on "if 7.4 fired" — that under-counts vs. sq-012's metric.
```
