<!-- /tree distill: read by .claude/skills/tree/SKILL.md only when /tree distill runs, directly or from /tree maintain's DISTILL step. Moved here verbatim from the skill (LLM-reduction item 414, 2026-12-22) so a load for another sub-command does not carry this body. § split-overcap below means split-overcap.md beside this file. -->

## Sub-Command: /tree distill <key>

Extract actionable kernel from a node, archive narrative content. Keeps Decision Rules
and Verified Values (the content that drives decisions); archives everything else.
Use when a node has accumulated narrative that inflates context without improving decisions.

```
# 1. Read the node
node=$(bash core/scripts/tree-read.sh --node <key>)
Read {node.file}

# 1.5. COHERENCE GATE (rb-94 / guard-896 / g-115-1534: triage by coherence,
#      not utility). util_ratio over-flags coherent low-RETRIEVAL nodes the same
#      way article_count=0 over-flagged content-bearing nodes (g-115-1534).
#      Before archiving anything, body-read the node and judge: do the ##
#      sections cohere as ONE tight document (clean Decision Rules + Verified
#      Values, narrative that supplies load-bearing context) flagged purely by
#      LOW RETRIEVAL? Low retrieval signals under-instrumentation / niche value,
#      NOT bloat — distilling it DESTROYS context. If COHERENT, do NOT distill —
#      record the durable judgment so it never re-surfaces as a utility candidate
#      (get_distill_candidates skips "distill" in maintain_exempt — crit1/crit2 only):
#        bash core/scripts/tree-update.sh --set <key> maintain_exempt '["distill"]'
#      (merge, don't clobber: if the node already carries a maintain_exempt list,
#       set the UNION, e.g. '["redistribute","distill"]')
#      and STOP. Only proceed to step 2+ when the node has genuine NARRATIVE
#      BLOAT (sections that inflate context without improving decisions).
#      Default to COHERENT when ambiguous — destroying context is worse than
#      leaving a slightly-long coherent node. EXCEPTION: the oversized-append-grown
#      structural trigger (trigger=oversized_append_grown / crit3, g-115-1570) is
#      NOT exempt — maintain_exempt:["distill"] suppresses only the utility
#      triggers, never crit3. But crit3 does NOT go straight to the rollup:
#      it takes the SHAPE FORK at 1.6 FIRST.

# 1.6. SHAPE FORK (guard-2109 / rb-6055 — MANDATORY before ANY destructive
#      reduction on a crit3 candidate). The crit3 trigger fires on SIZE and
#      never tests SHAPE, so it collects two shapes that keep-newest-N damages.
#      Measured: 3 of 3 crit3 nodes hand-examined in ONE maintain run were three
#      DIFFERENT shapes — the mixed case is the normal case, not the edge case.
#      Enumerate heading structure and per-section size FIRST — use RANGED
#      Reads (offset/limit); a full Read truncates exactly the node this fork is
#      for — then route on shape, never on total size.
#
#      ⚠ MEASURE **BYTES** PER SECTION, NOT LINE SPANS: a line span is wrong by up
#      to 7x, silently, in the direction that hides the dominant section, and a
#      RANGED Read of a table-dense node can be REFUSED at the 25,000-token cap
#      while it reports a small line count.
#      Rationale (WHY bytes, the measured case): core/config/rationale/tree-shape-fork-measured-cases.md
#      ONE CALL profiles it — a scoped call to the shared tool
#      (gap-111), never a hand-run awk, so its thresholds cannot drift from the
#      config that owns them:
#        Bash: bash core/scripts/tree-shape-fork.sh {node.file}   # --json to parse
#      Emits per-section bytes/%/lines/B-per-line/est-tokens, flags the tells
#      (DOMINANT, TABLE-shaped, OVER-CAP-ALONE) and suggests a partition count —
#      one child is often not enough. The dominant section is the finding,
#      whatever its line count says. It WITHHOLDS the (a)/(b)/(c)/(d) call by
#      design; that judgment is yours below.
#
#        (a) APPEND-GROWN SERIES — dated sections, newer supersedes older,
#            roughly UNIFORM section size.
#            -> keep-newest-N is correct. Proceed to step 2.
#
#        (b) CATALOG — sections are orthogonal and PERMANENT (per-lane,
#            per-component, per-failure-mode) and early sections are REFERENCED
#            BY later ones. keep-newest-N DELETES the foundational entries, and
#            the loss is unrecoverable in place (node .md bodies are written
#            UNFENCED). Correct operation is a SPLIT on the natural partition
#            key, keeping index + governance sections in the parent:
#            -> take the SPLIT-OVERCAP PATH FORK (§ split-overcap step 0 —
#               boundaries are INPUT, never inferred) and STOP. Do NOT distill.
#
#        (c) INVERTED-BLOAT SERIES — genuinely a series, but the NEWEST sections
#            are far LARGER than the old ones, so the cheap dense history is all
#            that keep-newest-N removes while nearly all the cost is retained.
#            -> NO CUT. Report the finding as per-entry size discipline and route
#               it to the node's active writer (board findings post). STOP.
#
#        (d) ONE SECTION DOMINATES — a SINGLE non-newest section holds >30% of the
#            node's BYTES. Shapes (a)-(c) all reason about newest-vs-oldest
#            ENTRIES, so none of them tests this and the fork routes it to (a) by
#            default. keep-newest-N then cannot reach the cap NO MATTER HOW MANY
#            entries it deletes, because the dominant section is not an entry —
#            so the rollup pays its full destructive cost and still leaves the
#            node unreadable. Two live cases, measured 2026-08-17: a series shard
#            whose index TABLE alone was over the 25k cap (archiving every dated
#            entry still left it 1.46x over cap), and a "catalog" node that was
#            76.7% dated series filed under a non-series heading. Numbers:
#            core/config/rationale/tree-shape-fork-measured-cases.md
#            -> Route by WHAT the dominant section IS, never by the crit3 label:
#               a mis-nested SERIES (dated subsections under a non-series heading)
#               -> SPLIT it out to its own child, then the parent is a catalog and
#                  the child is a pure shape (a) the standard rollup handles safely
#                  on a later pass. This is the CORRECT sequencing for a mixed
#                  node — do not try to fix both halves in one operation.
#               an INDEX/TABLE that is the node's quantitative ladder (read by
#                  fresh-eyes Decision Rule 11) -> it is the content that must
#                  SURVIVE. NO CUT of the table. Route per-row size discipline to
#                  its writer, subject to the SOLE-WRITER RULE below.
#            The tell that you are in (d) and not (a): the dated entries look
#            uniform and unremarkable, and the byte profile has one row an order
#            of magnitude above its neighbours. A line-span profile hides it —
#            see the MEASURE BYTES warning above.
#            Worked precedent: the catalog case above was split 4 ways on measured
#            natural boundaries (parent 284,057 -> 39,377 B, under both the 25k
#            cap and the 20k crit3 re-trigger), verbatim, `tree-split-verify.py`
#            lines=3634 matched=3634 missing=0. Note the honest side effect —
#            `--distill-candidates` went 822 -> 823, because one mixed node was
#            replaced by two pure series. A count-based debt metric got WORSE from
#            an operation that strictly improved the tree; judge this arm by
#            "is the most-retrieved node readable", not by the candidate count.
#
#      SOLE-WRITER RULE: a per-agent series shard has ONE owner. Never rewrite
#      another agent's sole-writer node wholesale — route the finding to its
#      writer instead. This holds even when the shape is (a) and the rollup
#      would otherwise be correct.
#
#      Default when ambiguous: treat as (b)/(c) and do NOT cut. A missed rollup
#      costs one cycle; a wrong one destroys referenced content with no fence
#      under it to recover from.
#
#      WHY THIS LIVES IN THE PSEUDOCODE and not only in the guardrail: the same
#      lesson was already carried behaviorally and a near-repeat still occurred
#      one day later on a different agent, because the pseudocode kept inviting
#      the error. A guardrail cannot outvote the instrument it guards.

# 2-7. Archive, rewrite, metadata, log, propagate: ONE call. The summary (2-3
# sentences on what is removed) is yours; name any extra section that must survive.
echo "<summary>" | bash core/scripts/tree-distill-apply.sh --key <key> \
    --node-path {node.file} [--keep-section "## <heading>" ...]
# It archives the original to $WORLD_DIR/knowledge/archive/<key>-<date>.md
# (verified by sha256), rewrites the node as front matter + title + summary +
# ## Decision Rules + ## Verified Values (+ kept sections) BYTE FOR BYTE (re-read
# and compared; a mismatch restores the original), stamps the front matter, then
# one batch: set growth_state distilled + propagate. That batch writes the
# tree_growth_log DISTILL row itself (_growth_log.py); do NOT hand-append one.
```
