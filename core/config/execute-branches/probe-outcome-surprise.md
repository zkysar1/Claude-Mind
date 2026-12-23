<!-- Body of /aspirations-execute's Phase 4.5 Probe-Outcome Surprise Detection (E7). Moved verbatim from .claude/skills/aspirations-execute/SKILL.md (LLM reduction, research item 44, 2026-12-18) so the common path stops loading it. Read only when Phase 4's primary action invoked a canonical probe. -->

### Probe-Outcome Surprise Detection (E7)

Runs IN ADDITION to the two branches above — they cover different signals.
external_changes covers world-changing actions the agent performed. CORRECTED
covers hypothesis outcomes. Probe-outcome surprise covers a third case:
Phase 4's primary action invoked a canonical probe (any script that reads
external system state — `infra-health.sh`, the agent's domain probes like
`efs-ssh.sh`, `operator-api.sh`, `state-replay`, `aws-exec.sh`, etc.) and the
probe output DIVERGES from documented expected values.

Without this check, drift between a script's hardcoded defaults and the
tree's documented values (the canonical drift class — rb-334 / guard-308 /
rb-389) sits in the execution archive only and never reaches the tree. The
next session re-discovers the same drift.

```
1. Detect probe execution: did the result text contain canonical-probe
   output? Look for command output blocks tagged with rc/exit codes,
   structured JSON responses, or output prefixed with a script name from
   `world/scripts/` or `core/scripts/`. Use judgment — this is LLM-driven
   detection, not regex.

   IF no probe was invoked this Phase 4: SKIP this sub-section entirely.

2. For each probe identified:
   a. What was probed? Short description (e.g., "service health endpoint",
      "remote filesystem listing", "API response shape").
   b. Find candidate documenting tree nodes:
        Bash: bash core/scripts/tree-find-node.sh --text "<probe topic>" --top 3
   c. For each candidate node, read briefly (front matter + Verified Values
      section + Key Insights). Extract documented:
        - Expected ports / URLs / endpoints
        - Documented field names / schema shape
        - Expected output format / sentinel values
        - Documented error patterns

3. Compute surprise per probe — pick the highest:
     port/URL/endpoint mismatch  → surprise 8 (HIGH)
     schema/field-shape divergence → surprise 7 (HIGH)
     missing documented field    → surprise 6 (MEDIUM-HIGH)
     silent empty output          → surprise 5 (MEDIUM — per rb-389,
                                    silent failure is non-zero signal but
                                    requires the two-probe rule before
                                    high-conviction conclusion)
     output matches documented   → surprise 0 (skip — no encoding needed)

   IF max surprise < 6: SKIP — drift not significant enough to encode.

4. File a knowledge_debt entry. node_key is the best-matching candidate
   node from step 2c (NOT null — we have a concrete target):

   echo '{
     "node_key": "<best-matching node key>",
     "reason": "probe-outcome-divergence: <probed thing> — <what diverged>",
     "source_goal": "<goal.id>",
     "priority": "HIGH",
     "created": "<today ISO>",
     "surprise_score": <integer 6-8>,
     "probe_script": "<canonical probe name>",
     "divergence_summary": "<one-line: documented X, observed Y>"
   }' | bash core/scripts/wm-append.sh knowledge_debt

5. Also queue an encoding observation in sensory_buffer so Phase 8's
   encoding pipeline picks it up via the high_surprise replay priority.
   Shape matches `core/config/memory-pipeline.yaml` `encoding_observation`
   template. Surprise score normalized to 0-1 (divide step-3 score by 10):

   echo '{
     "source_goal": "<goal.id>",
     "observation": "Probe drift detected: <divergence_summary>",
     "encoding_score": 0.0,
     "scores": {
       "novelty": 0.7,
       "outcome_impact": 0.6,
       "surprise": <surprise_score/10>,
       "goal_relevance": 0.5,
       "repetition_strength": 0.2
     },
     "target_article": "<best-matching node file>",
     "replay_priority": "high_surprise"
   }' | bash core/scripts/wm-append.sh sensory_buffer

6. Diary breadcrumb:
   echo '{"entry_type":"observation","goal_id":"<goal.id>","content":"E7 probe-outcome surprise: <summary>"}' | bash core/scripts/execution-diary.sh append

Fail-open: tree-find-node errors, wm-append errors, or empty candidate
lists → log to execution-diary, do not block downstream phases. The
debt-and-observation queue is a best-effort signal; missing one drift
detection is recoverable, blocking the loop is not.
```

Rationale (WHY HIGH priority and dual-write to both knowledge_debt and sensory_buffer): `core/config/rationale/aspirations-execute.md`
