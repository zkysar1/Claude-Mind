<!-- /review-hypotheses Mode 1: read only when the skill runs --resolve, --hypothesis <id> or no mode (LLM-reduction item 65). -->

## Mode 1: Resolve (`--resolve`)

Detects which active hypotheses have resolved, records outcomes, moves records, and updates the memory tree. **Does NOT trigger reflection or learning** — that is `--learn`'s job.

### Step 1: Load Hypotheses to Check

```
# Step 1.0: Pre-scan discovered-stage records orphaned past resolves_by (g-115-1629).
# Discovered records past resolves_by were invisible here (never resolved or scored). This sweep
# EXPIRES clearly-unresolvable ones (short/session horizon past the observation
# window -> archived UNRESOLVABLE, gate-exempt) and PROMOTES well-formed
# evaluable ones to active so the resolution loop below catches them THIS run.
Bash: py -3 core/scripts/hypothesis-discovered-overdue-sweep.py --apply --output json
# Parse {expired, promoted, needs_judgment}. `promoted` records are now
# active and appear in the load below.
# `needs_judgment` (under-formed, recently overdue) are SURFACED, not auto-
# resolved: for each, if evaluable, synthesize a claim from the position
# (guard-798: leaving discovered needs claim>=20 + a resolution method), then
# resolve/expire with judgment; else leave for the next cycle.
#
# ELIGIBLE LANE (g-115-4721). The sweep ALSO returns {eligible,
# eligible_promoted, eligible_needs_judgment}: discovered records past their
# eligibility floor but NOT yet overdue -- the interval that was watched by
# nothing. eligible_promoted is already folded into
# `promoted`, so it needs no separate handling. Handle `eligible_needs_judgment`
# exactly like needs_judgment WITH ONE EXCEPTION: never EXPIRE one -- its
# observation window is still open, and expiring it is the harm the lane exists
# to prevent. A future resolves_no_earlier_than is respected as a deliberate
# park, so nothing still parked appears in either bucket.
# READ `eligible`, NOT ONLY `overdue`: `overdue=0` is not "pipeline clean" (27
# eligible records sat unsurfaced, measured 2026-08-26).

# Step 1.0b (g-378-18901): report-only; read each `flagged` hypothesis against its landed goal or deposit.
Bash: bash core/scripts/hypothesis-landed-channel-sweep.sh --output json

# Load active + measurement-pending, drop micro, sort, print the census and apply
# the resolution time filter: one read-only call. measurement-pending is re-probed
# every cycle (g-115-465 / rb-754), and one past its hard resolves_by with the
# channel STILL empty is EXPIRED by Step 2.6a (g-115-1584 / rb-2122).
Bash: bash core/scripts/hypothesis-due-list.sh [--hypothesis <id>]
# Prints the CANDIDATE-SET CENSUS from this read (g-115-13478, rb-13112), never a
# prior pass's: active total; resolves_no_earlier_than arrived (the CANDIDATE SET,
# the figure Q1 is scored against); past resolves_by (a priority order inside it,
# by hypothesis-due-list.py `past_resolves_by`). A due list keyed on resolves_by alone is NOT the
# candidate set: at g-001-02 occurrence 79 it held 22 of an 84-record pool and
# missed a record that had arrived 13 days earlier. Then one `due` line per record
# to check, soonest first, and `skipped_not_due: N`. Exit 2 = the pipeline could
# not be read: say so, never "nothing due".
```

### Step 1.5: Load Domain Context

Before checking resolution, load background knowledge for each category represented.

```
Collect unique categories from candidate hypotheses
For each unique category:
  Bash: retrieve.sh --category {batch_category} --depth medium
  # Returns unified JSON with all data stores. Retrieval counters already incremented.

  Cache result — reuse for all hypotheses in same category
```

Use retrieved context to:
- Inform resolution interpretation (understand domain before judging outcome)
- Populate context_consulted manifest on each hypothesis record during Step 2
- Record: tree_nodes_read, pattern_signatures_checked, articles_read
- Leave context_gaps_identified empty (populated later by /reflect)

### Step 2: Check Each Hypothesis

For each active hypothesis:

```
-1. VERDICT CONTRACT AND WORKER EVIDENCE, BEFORE ANY PROBE OR MOVE (guard-870, g-306-200):
    Bash: bash core/scripts/hyp-capture-guard.sh --hypothesis-id <hypothesis-id> --with-record
    `record` is the pipeline record whole (the due lines omit `resolution_criteria`
    and `author`). Hold the verdict to `record.resolution_criteria` as written (a
    control window, a second read, an UNRESOLVABLE clause): a move made first
    satisfies none of them. record_read not "ok": run `pipeline-read.sh --id <id>`
    alone before any probe or move; never resolve without the contract.
    IF has_evidence (a worker Body's hyp_capture evidence): READ every entry's
      evidence_summary, and read the outcome_note of each goal in goal_ids,
      BEFORE forming your own verdict. Fold it into the normal Step 2 assessment.
    IF slot_read == "unreadable": the slot could not be read (daemon down,
      or the slot holds a non-list). This is NOT "no evidence" — it is "I could
      not look". Say so explicitly in the resolution's rationale rather than
      resolving as though the slot were empty, and do not let it pass as a
      clean check. slot_read == "empty" IS a clean check: the slot was read and
      holds nothing, which is the normal single-Body case.
    Evidence never blocks resolution: suggested_resolution is the worker's
    non-binding read, and you may resolve against it on the same evidence.

0. Resolution time filter: already applied by hypothesis-due-list.sh in Step 1.
   Check only its `due` records; add its skipped ones to
   resolve_result.skipped_not_due. Its rule: session horizon with resolves_by
   "session_end" is always due; otherwise the threshold (session: resolves_by;
   short/long: resolves_no_earlier_than, else end_date + 12 hours, else none)
   must not fall on a later calendar day than today (date-granular, naive UTC,
   as classify_eligible). --hypothesis <id> bypasses this filter (always checks).

1. Check resolution date:
   - Past due? → Likely resolved, check outcome
   - Within 48 hours? → Flag as "resolving soon" (the due line says RESOLVING_SOON)
   - Session horizon with resolves_by: session_end? → Always check

2. Determine resolution status using horizon-appropriate methods:

   # Session-horizon: self-check verification (lightweight)
   IF hypothesis.horizon == "session":
       IF hypothesis.verification == "self_check":
           Evaluate the hypothesis outcome using available local state:
             - File existence checks
             - State file inspection
             - Result of the action that was taken
             - Inline reasoning about the outcome
           If outcome determinable: record it and proceed to Step 3
           If outcome NOT determinable: skip (will retry next session)
       ELSE:
           Fall through to standard methods below

   # Short/long horizon: full external verification (in priority order)
   a. Domain-specific sub-skill (if available):
      Invoke the relevant resolution sub-skill for this hypothesis's category
      Sub-skills handle API calls, data fetching, and status interpretation

   b. WebSearch (general resolution check):
      WebSearch: "{hypothesis question} outcome result"
      WebSearch: "{hypothesis question} resolved decided"
      Look for authoritative sources confirming the outcome

   c. WebFetch (direct source check):
      If the hypothesis record includes a resolution_url or source_url,
      fetch it directly and check for outcome indicators

   d. Resolution timestamp:
      If resolves_no_earlier_than has passed and the hypothesis has a
      known binary outcome trigger (e.g., scheduled event), check if
      the triggering event has occurred. Scan for it from the record's
      formed_at, never from resolves_no_earlier_than: that field dates
      when the record may be RESOLVED, and the event can fall between
      formation and it (rb-100718). Before writing "no qualifying event
      yet", read the resolve goal's progress_note too.

2.9. Subject-liveness gate for zero-event windows (rb-3721, g-115-2403):
   IF the hypothesis predicts an EVENT COUNT over a time window AND the
   observed count is zero/absent:
       # A zero is three-way ambiguous — (a) predicted cause resolved,
       # (b) no exposure/traffic, (c) the SUBJECT was dead — and the count
       # alone cannot discriminate. Mirrors guard-346 (tool-signal zero).
       Check the subject (env/service/process) was alive AND exposed across
       the window BEFORE accepting the zero as evidence:
         - uptime/heartbeat probe or the record's own measurement_channel
         - open restore/outage goals naming the subject
         - usage/traffic channel for the window
       IF the liveness/exposure precondition collapsed for a material part
       of the window:
           outcome: UNRESOLVABLE (already in pipeline VALID_OUTCOMES;
           excluded from accuracy stats, so calibration stays clean)
           outcome_detail: name the collapse evidence (downtime span, restore
           goal id) + "re-form post-restore" when the prediction still matters
           SKIP Steps 3-4 for this hypothesis (do NOT record CORRECTED/CONFIRMED)

3. If resolution is confirmed:
   Record outcome:
     actual_outcome: "YES" | "NO" (or the relevant outcome value)
     resolution_date_actual: "YYYY-MM-DD"
     resolution_source: "How we verified (method + source)"

4. Compare hypothesis to outcome:
   our_hypothesis: "YES"
   confidence: 0.72
   actual_outcome: "NO"
   outcome: CORRECTED
   surprise: 7  # calculated from confidence gap
```

### Step 2.5: Source Agreement Check

When resolving a hypothesis using evidence from multiple sources:

```
sources = []  # collected during resolution research above

For each source consulted during Steps 1-2:
  sources.append({
    source_id: "{domain or identifier}",
    source_type: "{web_search | web_fetch | memory | user_input}",
    verdict: "{YES | NO | UNCLEAR}",  # does this source support the hypothesis?
    snippet: "{relevant excerpt, max 200 chars}"
  })

IF len(sources) == 0:
  source_validation = null  # nothing to validate

ELIF len(sources) == 1:
  source_validation = {
    sources_consulted_count: 1,
    agreement: "single_source",
    agreement_note: "",
    sources: sources
  }

ELSE:  # 2+ sources
  verdicts = [s.verdict for s in sources if s.verdict != "UNCLEAR"]
  IF len(verdicts) > 0 AND all verdicts same: agreement = "unanimous"
  ELSE:
    agreement = "contested"
    agreement_note = "Sources disagree: {summarize disagreement}"
    → Append to outcome_detail: "[SOURCE DISAGREEMENT: {agreement_note}]"

  source_validation = {
    sources_consulted_count: len(sources),
    agreement: agreement,
    agreement_note: agreement_note or "",
    sources: sources
  }
```

This does NOT block resolution. Contested sources are noted but the agent still makes a judgment call on the outcome.

### Step 2.6: Measurement-Pending Transition + Expiry (g-115-465 / rb-754 / g-115-1584)

Catches hypotheses that are past `resolves_no_earlier_than` but whose
measurement_channel produced no usable data. Without this step, such
hypotheses stay in `active` status indefinitely, bloating the active pool
and producing recurring INCONCLUSIVE results every cycle.

Step 2.6a (g-115-1584 / rb-2122) closes the back half of that lifecycle: a
record ALREADY shelved in measurement-pending whose hard `resolves_by`
deadline has now passed with the channel still empty is EXPIRED (moved to
archived, outcome=EXPIRED) instead of being re-shelved. Without it the
measurement-pending stage was a one-way shelf with no auto-expiry — it grew
unbounded (g-001-02 had to hand-archive 35 past-deadline records). The data
model already documents this transition as intended (`pipeline.py` VALID_STAGES
note: "measurement-pending→archived (at resolves_by absolute deadline)"); this
step wires the trigger. Expiry is symmetric to Step 4.0's active-record expiry:
EXPIRED records land in `archived` (never `resolved`), so they are excluded from
accuracy stats (compute_meta counts only CONFIRMED/CORRECTED) and carry no ABC
input for Mode 2 -- an EXPIRED record aged out unmeasured, so there is no
prediction-that-met-reality to chain.

How Mode 2's `--unreflected` count reads these archived records (it is
dominated by them; never read it as a reflection backlog):
`core/config/rationale/hypothesis-expiry.md`.

Five gap subtypes (catalog at `world/knowledge/tree/system/system-constraints-loop/measurement-and-signal-semantics/hypothesis-measurement-gap.md`):
- **infra-missing**: writer/source emitter doesn't exist
- **session-empty**: infrastructure exists but no events produced
- **schema-missing**: source records exist, specific field absent
- **log-inaccessible**: log path not at world root, agent can't read it
- (catch-all): new shapes flagged for taxonomy update

```
After Steps 2 + 2.5 complete for a hypothesis:

IF actual_outcome was determined: continue to Step 3 (resolved path)

ELIF threshold (resolves_no_earlier_than) has passed AND
     resolution attempt completed AND
     no value was observable in measurement_channel:

    # ── Step 2.6a: HARD-DEADLINE expiry for already-shelved records (g-115-1584 / rb-2122) ──
    # A measurement-pending record (Step 1's re-probe load) whose hard resolves_by has
    # passed is EXPIRED to archived instead of re-shelved. The script applies the rule
    # (hypothesis-due-list.py `past_resolves_by`: a date-only resolves_by means the END
    # of that day) and writes this step's merge; no hand date compare, no typed merge.
    IF record.stage == "measurement-pending" AND record.resolves_by is not null:
        Bash: bash core/scripts/hypothesis-resolve-move.sh <id> --expire 2.6a
        "expired": true → add to resolve_result.expired_measurement_pending.
            Log: "EXPIRED measurement-pending {id} — resolves_by {resolves_by} passed, channel still empty"
            Continue to next hypothesis.
        "expired": false → not passed: fall through to the (re-)shelve below.
        Exit 2 (nothing written): a resolves_by that does not parse is not passed, so fall
            through; for any other refusal, report its error. Exit 1 or 3: report it (3: the
            move may have landed, read the record before any retry).
    # ── end Step 2.6a — records below have no passed hard deadline; (re-)shelve ──

    # Classify the gap subtype based on attempt failure mode
    gap_subtype = (
        "infra-missing"     IF writer/script doesn't exist OR returned no records
        "session-empty"     IF source schema present but zero matching records
        "schema-missing"    IF source records exist but expected field absent
        "log-inaccessible"  IF log file not findable at expected path
        "other"             otherwise
    )

    # Build measurement-pending merge JSON
    merge = {
        "stage": "measurement-pending",  # set by pipeline-move
        "measurement_pending": true,
        "measurement_pending_set_at": "<now-iso>",
        "measurement_gap_subtype": gap_subtype,
        "measurement_gap_detail": "<one-sentence explanation of what was probed and what came back>",
        "context_consulted": <as in Step 4.1>,
    }

    echo '<merge-json>' | bash core/scripts/pipeline-move.sh <id> measurement-pending

    # Skip Step 3, Step 4. The hypothesis is shelved until evidence appears.
    Add to resolve_result.measurement_pending list (separate from newly_resolved).
    Continue to next hypothesis.

ELSE: leave in active (resolution date arrived but channel returned a value
      that could not be classified — judgment call still possible next cycle)
```

Migration: on first run after this step ships, all 5 hypotheses listed in
`g-115-462` investigation report transition automatically. Subsequent runs
re-probe the channel — if data appears, the hypothesis moves through the
normal Step 2/3/4 path (now starting from `measurement-pending` instead of
`active`).

### Step 3: Record Outcome

```
For each resolved hypothesis:
    1. Determine outcome:
       - Compare our_hypothesis against actual_outcome
       - outcome: "CONFIRMED" if hypothesis matches outcome, "CORRECTED" if not

    2. Calculate surprise — INVOKE the helper; do NOT restate the formula:
       Bash: bash core/scripts/reflect-bookkeeping.sh surprise \
               --outcome {outcome} --confidence {confidence}
       Parse stdout JSON → surprise (0-10), high_surprise (bool).
       # `compute_surprise()` in reflect-bookkeeping.py is the SINGLE
       # implementation — reflect --batch-micro calls the same function.
       # Until g-115-3594 this step carried a prose COPY of the arithmetic
       # that no script could reach, so the two could drift silently and only
       # whichever copy an LLM happened to read would apply.
       # --confidence is REQUIRED: omitting it exits 2 rather than silently
       # scoring 5 off the flag's shared default.
       # High surprise = high confidence + wrong, or low confidence + right.

    3. Update the pipeline record with:
       - outcome: CONFIRMED | CORRECTED
       - confidence: (preserved from hypothesis)
       - surprise: (from the helper above — never recomputed inline)
       - resolution_summary: "CONFIRMED — predicted {X} with {confidence}% confidence"
         or "CORRECTED — predicted {X}, actual was {Y}"

    4. Include outcome in resolution output:
       "Result: CONFIRMED — predicted YES with 72% confidence"
       or "Result: CORRECTED — predicted YES with 72% confidence, actual was NO"
```

### Step 3.5: Broad Re-Retrieve on High Surprise (G3 / R5)

When a resolution carries `surprise >= 7`, the just-recorded outcome likely
falsifies one or more downstream beliefs / reasoning-bank entries / pattern
signatures that the hypothesis was implicitly endorsing. Step 1.5's batch
retrieval was shallow-to-medium — adequate for predicting outcomes, but
insufficient for finding ALL the entries a surprising correction may affect.

Per `.claude/rules/retrieve-before-deciding.md` decision point 3 ("resolving a
surprising hypothesis"), this step retrieves category-broadly BEFORE the
atomic move so the Tree Update Protocol (Steps 4.5 + Tree Steps 1-5) and any
downstream `/reflect` calls operate on a complete reconciliation candidate set.

```
IF surprise >= 7:
    # Broad retrieve at deep depth — supplementary stores AND tree nodes
    Bash: retrieve.sh --category {hypothesis.category} --depth deep

    From the returned JSON, mark candidates for reconciliation review:
      - beliefs[] whose claim predicts or depends on the just-falsified outcome
      - reasoning_bank[] entries whose content endorses the (now-falsified) prediction
      - pattern_signatures[] whose trigger matches the resolution shape
      - tree_nodes[] whose capability_level was anchored on this outcome class

    Append to the merge JSON built in Step 4.1:
      reconciliation_candidates:
        beliefs: [bel-NNN, ...]            # IDs only — /reflect dereferences later
        reasoning_bank: [rb-NNN, ...]
        pattern_signatures: [sig-NNN, ...]
        tree_nodes: [<node.key>, ...]

    If retrieve.sh returns nothing relevant to the falsification:
      reconciliation_candidates: { beliefs: [], reasoning_bank: [],
                                   pattern_signatures: [], tree_nodes: [] }
      (still record the empty manifest — proof retrieval was attempted)

    # E10 (confidence recalibration of the consulted tree nodes) runs in Step
    # 4.3, AFTER the atomic move: Step 4.2's wrapper records the tested node's
    # confidence for the calibration ledger, so recalibrating here would record
    # a value this verdict had already lowered (g-306-553).

ELIF surprise >= 5:
    # Medium-surprise — re-use Step 1.5 cached batch retrieval, no new probe
    Carry forward the same context_consulted manifest; do not extend it

ELSE:
    # Low surprise (≤4): hypothesis was well-calibrated, no broad re-retrieve
    Skip this step entirely
```

This step is fail-open: if the retrieve.sh call errors, log the failure and
record `reconciliation_candidates: { error: "<message>" }` — proceed to Step 4.
A failed broad retrieve must NOT block the atomic resolve write.

### Step 4: Move Resolved Hypotheses (ATOMIC — complete ALL steps for each hypothesis)

For each resolved hypothesis, execute this checklist IN ORDER.

```
□ 4.0  CHECK EXPIRATION (hypothesis goals only):
       IF the record has resolves_by AND outcome is still undetermined:
         - Bash: bash core/scripts/hypothesis-resolve-move.sh <id> --expire 4.0
           (the Step 2.6a rule; it sends exactly {"outcome":"EXPIRED"})
         - "expired": true → Return "EXPIRED" to calling skill and SKIP remaining
           steps 4.1-4.2 for this record
         - "expired": false, or exit 2 on a resolves_by that does not parse: not
           expired, nothing written. Any other exit: report its error.

□ 4.1  WHAT YOU SUPPLY (one JSON object, only what you judged):
       - outcome: CONFIRMED | CORRECTED
       - outcome_detail: the resolution summary, with >=1 verifiable pointer
         (goal-id, commit SHA, file:line, rb-/guard-/exp- id, script name, a
         measured percentage) or the move is refused
         (resolution_evidence_required, g-303-27). For a genuinely pointer-free
         resolution add "evidence_override": "<reason>".
       - node_verdict (ONLY when the record carries tests_node): survived |
         refuted | revised | unknown, judging the linked tree node's CLAIM, not
         the prediction. Required on CORRECTED (guard-2728); on CONFIRMED it may
         be omitted (derived from tests_node.stance). pipeline.md § Tested-Node Link.
       - source_validation (Step 2.5) and reconciliation_candidates (Step 3.5)
         when built; context_consulted (short/long) WHOLE: every key the record
         already holds plus the Step 1.5/2 reads, because the move replaces the
         field. When nothing was read, leave it out.
       Leave out surprise (the daemon derives it, g-115-3801) and the fields the
       script writes: horizon, process_score, replay_metadata, context_quality,
       reflected.

□ 4.2  ATOMIC MOVE+UPDATE (one call):
       echo '<4.1 JSON>' | bash core/scripts/hypothesis-resolve-move.sh <id>
       It reads the record's confidence, horizon and tests_node; refuses (exit 2,
       nothing written) a bad outcome, an empty outcome_detail or a missing
       node_verdict; adds the horizon's fields (short/long: replay_metadata,
       context_quality pending, and the reflect-bookkeeping.sh
       dual-classification pair, flat and under process_score, never by hand,
       guard-1604; session: none) and
       reflected: false; then pipes it to `pipeline-move.sh <id> resolved` and
       checks the record that prints. Exit 1: the daemon refused (its error is
       printed); 3: moved, but a field it sent is missing, or no answer
       in time: read the record before any retry.

GATE: Do NOT proceed to the next hypothesis until the call exits 0.
If it exits non-zero, STOP and report the error — do not partially resolve.

□ 4.3  E10 RECALIBRATION — only after 4.2 succeeded (moved from Step 3.5, g-306-553):
       # Cross-reference confidence recalibration on high-surprise CORRECTED
       # outcomes. Phase 8 will encode the ONE node it picks; this loop touches
       # ALL cited nodes that didn't make it into the encoding bundle but were
       # implicitly endorsing the falsified prediction.
       # WHY AFTER THE MOVE: 4.2's wrapper records the tested node's confidence
       # (tests_node) in the calibration ledger as it stood when judged, and the
       # tested node is usually among the nodes read. Lowering it first recorded
       # the value this verdict had already moved.
       IF surprise >= 7 AND outcome == "CORRECTED" AND context_consulted.tree_nodes_read is non-empty:
           Bash: echo '<context_consulted.tree_nodes_read as a JSON list>' \
             | bash core/scripts/reflect-bookkeeping.sh surprise-recalibrate \
                 --surprise <surprise> --outcome CORRECTED
           # One call: reads each node, lowers confidence 0.05 (floor 0.0) and
           # writes every change in one tree batch stamped surprise-recalibration.
           Log the summary line with hypothesis {hypothesis.id}. Exit 1 (unreadable
           or failed nodes listed) is fail-open: log and continue. The
           resolution is already recorded; a recalibration failure never undoes it.
```

### Step 4.5: Rate Context Quality (Retrieval Protocol Phase 5)

For each hypothesis just resolved in Step 4, rate the context loaded during Step 1.5:

```
For each resolved hypothesis:
    Read its context_consulted section

    Rate usefulness:
      - Did loaded tree nodes, patterns, guardrails, or beliefs help interpret the outcome?
      - Correctly predicted + context supported reasoning → "helpful"
      - Context present but didn't influence resolution interpretation → "neutral"
      - Context pointed toward wrong interpretation → "misleading"
      - Context had no bearing on this hypothesis → "irrelevant"

    Identify most_valuable_source:
      Which loaded item (tree node, pattern, guardrail, belief, experiential record)
      was most useful? Format: "{layer}:{id}"

    Identify least_valuable_source:
      Which loaded item added least value or was noise? Format: "{layer}:{id}"

    Write to resolved record's context_consulted.context_quality:
      usefulness: {rating}
      most_valuable_source: {layer:id}
      least_valuable_source: {layer:id}
      chain_note: "{one-sentence explanation}"

    If no context was loaded (empty context_consulted): set usefulness: "irrelevant"
    If unable to judge: leave usefulness: "pending" (finalized by /reflect)
```

### Step 5: Check for Triggered Reviews

Check if any auto-review triggers are met:

| Trigger | Condition | Action |
|---|---|---|
| Streak break | 3+ consecutive corrected | Flag for priority learning |
| High-confidence miss | Confidence > 0.80 AND corrected | Flag for priority violation analysis |
| Low-confidence hit | Confidence < 0.50 AND confirmed | Flag for underconfidence review |
| New category success | First confirmed in a category | Flag as potential strength |
| Stale hypothesis | Active > 90 days, no resolution | Check if hypothesis is still trackable |
| Category drift | 5+ hypotheses in one category, 0 in others | Flag for exploration |

If triggered: write triggered review flags to the resolve_result (consumed by callers for alerting).

### Step 6: Return Resolve Result

Return a structured summary (consumed by `/boot` for reporting, and by `--full-cycle` for chaining):

```yaml
resolve_result:
  newly_resolved: N
  already_resolved: M
  still_active: K
  skipped_not_due: J          # hypotheses whose resolves_no_earlier_than hasn't arrived
  resolving_soon: L           # within 48 hours of resolving
  measurement_pending: P      # shelved this cycle (Step 2.6 — channel empty, no hard deadline passed)
  expired_measurement_pending: Q  # archived/EXPIRED this cycle (Step 2.6a — past resolves_by, channel still empty)
  triggered_reviews: [...]   # any flags from Step 5
  resolved_hypotheses:
    - id: "2026-03-15_record-slug"
      question: "Will X happen?"
      predicted: "YES"
      confidence: 0.72
      actual: "NO"
      outcome: CORRECTED
      surprise: 7
      reflected: false
```

### Tree Update Protocol (after resolution)

After resolving any hypothesis, update the memory tree:

#### Tree Step 1: Recalculate Category Accuracy
```
category = resolved_hypothesis.category
bash core/scripts/tree-accuracy-sync.sh
# Recounts confirmed / total resolved for every category and writes accuracy, sample_size and
# confidence onto the node the registry names for it (accuracy_node, else tree_node), then
# propagates. A category under unresolved_categories has no node: nothing was written for it.
# Never set these fields by hand, and never look the node up by text.
```

#### Tree Step 2: Update Affected Node (Dynamic Lookup)
```
# Use the registry — never hardcode paths at any depth, never text-match the name. One JSON line
# per label, in order, each naming its "query". Exit 2: a store is unreadable, no line answers: skip Tree Steps 2-4.
found, perf, acc = $(bash core/scripts/category-resolve.sh --label "{category}" --label performance-tracking --label hypothesis-accuracy)
IF found.accuracy_node is null:
    Output: "no node for category {category} ({found.reason})"   # nothing for Tree Step 5 to propagate
ELSE:
    node=$(bash core/scripts/tree-read.sh --node {found.accuracy_node})   # node.key, node.file, the values the sync wrote
    Read node.file
```

#### Tree Step 3: Update Performance Tracking Node (Dynamic Lookup)
```
IF perf.answer == "node":   # Tree Step 2's line 2; else skip: this world registered no such node
    Read perf.file
    Update outcome record, category outcome breakdown
```

#### Tree Step 4: Update Accuracy Tracking Node (Dynamic Lookup)
```
IF acc.answer == "node":   # Tree Step 2's line 3; else skip: this world registered no such node
    Read acc.file
    Update overall accuracy, category breakdown, batch data
```

#### Tree Step 5: Propagate Capability Changes
```
If any node's capability_level changed:
  result=$(bash core/scripts/tree-propagate.sh <node.key>)
  # Returns: {source_node, ancestors_updated: [...], capability_changes: [...]}
  IF result.capability_changes is non-empty:
    For each changed ancestor: Read ancestor.file (.md)
    - Update parent node's capability map and topic summary
  If root-level domain summary affected:
    bash core/scripts/tree-update.sh --set root summary "<updated>"
  Log: "CAPABILITY UNLOCK: {topic} → {new_level}"
  Announce in output: "Category {X} unlocked {LEVEL} level!"
```
