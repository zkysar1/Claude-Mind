<!-- Body of /aspirations-execute's Phase 4.05 (drift check and E13 chunked-encoding producer). Moved from .claude/skills/aspirations-execute/SKILL.md (LLM reduction, research item 44, 2026-12-18) so the common path stops loading it. Read only when retrieval-drift.sh reports long (over 1800 s or 4000 result chars). -->

## Phase 4.05: Mid-Execution Drift Check (G4 / R11)

Rationale (WHY drift-check fires for long executions and why the snapshot ages out): `core/config/rationale/aspirations-execute.md`

`rd` is the `retrieval-drift.sh` output that opened Phase 4.05. It re-ran
retrieve.sh as Phase 4 did (shallow, read-only, goal.category), kept what is
newer than this goal's phase-start marker and, on drift, wrote the breadcrumb.

```
IF rd.drift is true:
    Log: "MID-EXECUTION DRIFT: {rd.elapsed_sec}s elapsed, {N} new entries"
    Judge which of new_rb, new_guardrails and nodes_updated (and same_day:
    dated today, maybe before the start) constrain the remaining phases or
    contradict what Phase 4 wrote. Pass that into Phase 4.1's guardrail
    consultation so it uses the fresh set, not the stale snapshot.
IF rd.drift is null (blind_lanes, or retrieve_rc / error): log it; never
    read null as no drift.
Otherwise, or on null: proceed with Phase 4's snapshot.
```

Fail-open: the script exits 0 on a failed retrieve; the drift check must not
block post-execution phases.

### Phase 4.05 Chunked-Encoding Producer (E13)

Rationale (WHY long results are chunked instead of bundled, and the producer/consumer split): `core/config/rationale/aspirations-execute.md`

```
IF rd.long:
    # Continue past the drift check above. Add CHUNKING below.

    # Segment result.text by natural boundaries:
    #   - ### Markdown headings
    #   - distinct tool-output blocks (e.g., "▸" prefixes)
    #   - paragraph breaks where topic shifts
    # Cap at 5 chunks (above that, the encoding-pass cost > value).
    # Skip if result.text has no natural splits (single coherent finding).

    chunks = split_result_by_boundaries(result.text, max_chunks=5)
    IF len(chunks) <= 1: SKIP rest of chunked-encoding producer
                          (one bundled payload is fine)

    For each chunk_idx, chunk_text in enumerate(chunks):
        # Score this chunk independently per Section A of the digest
        scores = {
          "novelty":            <agent self-rates 0-1>,
          "outcome_impact":     <agent self-rates 0-1>,
          "surprise":           <agent self-rates 0-1>,
          "goal_relevance":     <agent self-rates 0-1>,
          "repetition_strength": <agent self-rates 0-1>
        }
        # Classify content_type by chunk inspection
        content_type = "finding" | "decision" | "code-change" | "observation"
        # Identify target node (or null) by topic
        target_article = <node_key from tree-find-node, or null>

        Bash: echo '{
          "source_goal": "<goal.id>",
          "chunk_idx": <idx>,
          "chunk_total": <len(chunks)>,
          "chunk_text": "<chunk_text[:2000]>",
          "content_type": "<type>",
          "scores": <scores>,
          "target_article": <key or null>,
          "replay_priority": "<replay-priority>"
        }' | bash core/scripts/wm-append.sh sensory_buffer

    Bash: echo '{"entry_type":"observation","goal_id":"<goal.id>","content":"E13 chunked encoding: <N> chunks emitted from <result_size> chars"}' | bash core/scripts/execution-diary.sh append
```

Fail-open: chunk-append errors log to execution-diary but never block
Phase 4-post. Phase 8 consumes whatever chunks landed.
