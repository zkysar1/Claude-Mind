# Strategic Scan: World-Scoped Phases, By-Hand Fallback

Read by `.claude/skills/aspirations-strategic-scan/SKILL.md` Step 0.5 only when
`strategic-scan-world.sh ensure` returns 2 or 3. When it returns 0 or 4, the snapshot has
already run these bodies (g-115-10714), so this file is not read; on 4 only what its
stderr names is done by hand.

Moved out of the skill so a working pass doesn't read about 50 KB it never runs. Two
parts stay in the skill because a snapshot pass uses them too: the S2a attach (Phase S2,
which reads it and its stop condition from `core/config/strategic-scan-owned-signals.md`
§ S2a), and S3b (Phase S3). The bodies below point to them.

## Phase S2: Knowledge Frontier Scan

> S2a and S2b come from Step 0.5; this body is their by-hand fallback.

Read the knowledge tree and identify areas where knowledge is aging, thin,
or has open questions. These are not problems to fix -- they are opportunities
to explore.

```
Read core/config/aspirations.yaml -> strategic_scan config

# S2a: Stale FRONTIER nodes -- immature knowledge that may have drifted/been neglected.
# CALIBRATION (g-115-1410): scope to capability_level=="EXPLORE" (the genuinely
# under-development frontier). The prior `not in ("MASTER",)` exclusion was INERT --
# this tree has 0 MASTER nodes (caps are EXPLORE/CALIBRATE/EXPLOIT/REFERENCE), so it
# excluded nothing and flagged 93% of 1090 nodes (raw age != drift). Mature EXPLOIT and
# maturing CALIBRATE being old is not drift; a stale EXPLORE node is neglected frontier.
Bash: tree-read.sh --summary
tree_summary = parse result
# tree-read.sh --summary returns {nodes:{node_key:{...fields}},total} -- a DICT
# keyed by node-key, NOT a list of node dicts. Iterate .items() and bind the
# dict KEY as node.key (the value dict carries no self-key field). Iterating
# tree_summary directly yields only the 2 top-level keys (nodes,total) and 0
# frontier signals -- inert detection. Companion to g-115-1410 (which fixed the
# S2 FILTER predicates); this fixes the iteration SHAPE. (g-115-1420)
node_list = [{**node_val, "key": node_key} for node_key, node_val in tree_summary["nodes"].items()]
# REGRESSION GUARD (g-115-1420): this tree has EXPLORE-capability nodes, so a
# correctly-shaped iteration MUST yield a nonzero EXPLORE count. explore_count == 0
# is the iteration-shape-regression symptom (the {nodes,total} dict-key bug) --
# re-check the .items() iteration above before trusting "no frontier signals".
explore_count = sum(1 for node in node_list if node.capability_level == "EXPLORE")
IF explore_count == 0:
    Output: ">> WARN strategic-scan S2: 0 EXPLORE among {len(node_list)} nodes -- likely iteration-shape regression (g-115-1420); verify tree_summary['nodes'].items() iteration before trusting 'no frontier signals'"
stale_nodes = [node for node in node_list
               if node.last_updated and days_since(node.last_updated) > strategic_scan.knowledge_staleness_days
               and node.capability_level == "EXPLORE"]

# TRIGGER-TYPE SPLIT (g-001-258; rb-806). `last_updated` is bumped by STRUCTURAL
# tree operations — decompose / merge / distill / re-parent — which RELOCATE prose
# without re-verifying it. So a structurally-stamped node's age is UNDERSTATED and
# it is stale by MORE than this list says. Measured 2026-07-30: two SAM.gov API
# reference nodes read "61d" while their real content age was ~5 months
# (predecessor_research_date 2026-02-28); both stamps came from one /tree maintain
# decompose.
#
# SCOPE IS BOUNDED — do not treat the whole list as suspect. Of the 18 stale
# EXPLORE nodes measured that day, 3 (17%) carried a structural trigger and 15
# (83%) carried substantive ones whose dates ARE meaningful. An earlier draft of
# rb-806 over-claimed this as systemic and was retracted after measuring.
#
# READ FRONT MATTER, NOT THE INDEX: _tree.yaml carries last_update_trigger for
# only 4/164 nodes and content_verified for 0/164, so the index cannot answer
# this. Reading front matter for JUST the stale set (~18 files) is cheap; do not
# read it for all 164.
# RESOLVE `node.file` BEFORE OPENING IT — IT IS A VIRTUAL PATH, AND THE FAILURE IS
# SILENT (guard-1102). `tree-read.sh --summary` emits `file` as
# `world/knowledge/tree/...`, but `world/` is an EXTERNAL path: only the
# PreToolUse[Write|Edit] hook rewrites that prefix, and it does NOT reach Bash args or
# a Python `open()`. So opening node.file directly finds nothing, every `_trigger`
# reads None, `understated` comes back EMPTY, and this whole detector reports a
# confident "0/N structural" — which is exactly the all-clear a reader wants to see.
# Measured 2026-08-05 (alpha): first pass printed `STRUCTURAL: 0/9` having
# opened ZERO of 9 files; the corrected pass opened 9/9 and found 1 (`solver-v0-audits`,
# `type: distill`). The detector rb-806 built to catch understated staleness had itself
# been silently understating to zero.
#   Bash: source core/scripts/_paths.sh   -> exports $WORLD_PATH
#   resolve(f) = os.path.join($WORLD_PATH, f[len("world/"):]) if f.startswith("world/") else f
# CARRY THE CONTROL, NOT JUST THE FIX: count files actually OPENED and assert it equals
# len(stale_nodes). Without that count the broken and the healthy run are textually
# identical — both print a small number and no error (self.md: run a positive control
# before believing a zero; guard-1419: a zero with two explanations must be
# disambiguated). If opened < len(stale_nodes), the path resolution is wrong again —
# report that, and do NOT report the structural count as a measurement.
# ADDITIONS ARE MEASURED BEFORE THEY LAND (guard-1562/guard-2499: enumerate what
# NEWLY fires). The class caught is "a MECHANICAL stamp bumped last_updated without
# re-verifying content" — wider than reshaping, which is why `backfill` joined
# 2026-08-06: one 2026-05-10 front-matter event (`source: tree-fm-backfill`) is
# still CURRENT on 326 nodes, ~4x `decompose` (72) + `distill` (15) combined.
# `node_split` + `node_fold` joined 2026-08-22 (zeta, 6.8.0-137-generic,
# census of 1567 tree .md): a split relocates prose into two nodes, a fold dissolves
# a pointer to inline detail elsewhere — reshape, no re-verify. Blast radius then:
# node_split 2 fleet-wide, BOTH inside the stale screen (2/30 -> 4/30); node_fold 18
# fleet-wide, 0 inside it. `merge` + `re-parent`/`reparent` are CURRENT on 0 — inert,
# kept so a future one is caught. Readings: world/readings/strategic-scan-readings.md
STRUCTURAL_TRIGGERS = {"decompose", "merge", "distill", "re-parent", "reparent",
                       "backfill", "node_split", "node_fold"}
opened = 0
FOR EACH node in stale_nodes:
    Read the node's own .md front matter at resolve(node.file); opened += 1 on success
    node._trigger = front_matter.last_update_trigger.type
        # TWO SHAPES, AND THE NESTED ONE DOMINATES — measured 2026-08-06 (alpha)
        # over the live stale set: 8 of 9 nested, 1 flat. So a reader who
        # takes "may be a bare string" as the common case writes a flat-first
        # parser and zeroes the detector.
        #   nested (8/9):  last_update_trigger:\n  type: distill      <- value is .type
        #   flat   (1/9):  last_update_trigger: "g-335-594 (measured..." <- free text
        # THE REGEX TRAP, EXACTLY: `last_update_trigger:\s*(?:\n\s+type:\s*)?([A-Za-z_-]+)`
        # looks correct and is not. `\s*` is greedy, eats the newline+indent, the
        # optional nested group then cannot match, and the capture returns the
        # literal token "type" — which is not in STRUCTURAL_TRIGGERS, so every
        # nested node reads non-structural and the count is a confident 0.
        # Use `[ \t]*` for that first gap (it must not cross the newline):
        #   last_update_trigger:[ \t]*(?:\n\s+type:[ \t]*)?["']?([A-Za-z_][A-Za-z0-9_-]*)
    node._content_verified = front_matter.content_verified   (optional, hand-written
        at re-verify time; when present it is the TRUE content date — prefer it over
        last_updated. Nothing writes it automatically and that is deliberate: it is
        an opt-in annotation, not a required field, so its absence means "unknown",
        never "fresh".)
understated = [n for n in stale_nodes if str(n._trigger or "").lower() in STRUCTURAL_TRIGGERS]

# CONTROL GATE — read this BEFORE reading `understated`.
IF opened < len(stale_nodes):
    Output: ">> WARN S2a: opened {opened}/{len(stale_nodes)} stale-node files — path resolution is broken (guard-1102). The structural count below is NOT a measurement; fix resolve() before believing it."
    # Do NOT emit the 'STRUCTURAL' line below off a partial read — a 0 produced by
    # unopened files is indistinguishable from a genuine clean result.
    # ASSERT $WORLD_PATH BEFORE BLAMING resolve() — the diagnostic above names
    # resolve(), and on 2026-08-13 (zeta, uname -r
    # 6.8.0-137-generic) resolve() was CORRECT and `opened 0/26` still fired.
    # `subprocess.run(..., shell=True)` uses **/bin/sh** (dash on the Linux
    # boxes), where `source` is not a builtin — so
    # `source core/scripts/_paths.sh && echo $WORLD_PATH` emitted the single line
    # `sh: 1: source: not found` on STDERR and returned an EMPTY stdout. WORLD
    # then joined to a relative path and every open failed. Pass
    # `executable="/bin/bash"` (or invoke `bash -c`). Third distinct mechanism
    # behind an identical `opened 0/N`: (1) unresolved `world/` prefix,
    # (2) resolved-but-misparsed trigger regex below, (3) the resolver's own
    # shell. So `opened 0/N` localises nothing on its own — assert
    # `WORLD and os.path.isdir(WORLD)` at the top and let the resolver die loud,
    # which distinguishes (3) from (1) in one line. Encoded here rather than only
    # in the run narrative per guard-2462 — a diagnosis whose only home is prose
    # expires with the artifact containing it.

# THE CONTROL ABOVE GUARDS THE READ, NOT THE PARSE — and the two failures print
# the SAME NUMBER. Measured 2026-08-06 (alpha): a run that opened 9/9 and
# passed this gate cleanly still reported `STRUCTURAL: 0/9`, because the trigger
# regex captured the literal "type" (see the trap on the extraction line above).
# The true value was 1/9 — `solver-v0-audits`, `type: distill` — the SAME node
# and SAME count the 2026-08-05 corrected pass found. So AS OF THAT DATE this
# detector had produced the identical wrong answer twice, one day apart, by two
# INDEPENDENT mechanisms: first the files were never opened, then they were
# opened and misread. `opened == len(stale_nodes)` certifies only that bytes
# arrived. (A THIRD mechanism was measured 2026-08-13 — see the CONTROL GATE
# block above. "Two" here is a dated waypoint, not the current count; the
# enumeration lives in one place, at the gate, so it does not fork.)
# THE POSITIVE CONTROL FOR THE PARSE (guard-2421): the cheapest check is the
# contradicting prior you already hold — this very block records that the last
# corrected pass found 2 of 8 (2026-08-08, alpha): `solver-v0-audits`
# (distill) — the same node every corrected pass has found — plus
# `adoption-strategy-patterns` (backfill), which became detectable only when
# `backfill` joined STRUCTURAL_TRIGGERS on 2026-08-06. A fresh 0 CONTRADICTS a
# written prior measurement, so believe the prior and re-read before reporting.
# CONFIRMED TWICE MORE — same 2 of 8, same two nodes, same 30d threshold:
# 2026-08-09 (zeta) and 2026-08-10 (echo, uname -r
# 6.8.0-136-generic, opened 8/8). Three boxes across three days, count AND
# membership unchanged. So the prior is stable, not a one-box artifact.
# ON 2026-08-11 IT READ 3 of 18 AT THE SAME 30d THRESHOLD — AND THE PRIOR WAS
# CONFIRMED, NOT BROKEN (past tense deliberate: this figure is a dated waypoint
# in the 8 -> 18 story below, NOT the current reading — see the roster paragraph
# for that. It said "NOW READS" until 2026-08-12, by which point the live value
# was 26 and the present tense asserted a stale number, which is the rb-5818
# expired-reason class this file warns about twice elsewhere)
# (2026-08-11, echo, uname -r 6.8.0-136-generic, opened
# 18/18). Both known nodes are still present and still structural
# (`solver-v0-audits` 44d distill, `adoption-strategy-patterns` 95d backfill);
# the third is `infrastructure-performance` (decompose). What moved is the
# DENOMINATOR: **10 of the 18 sit at exactly 31d**, one cohort that crossed the
# 30d line together in the ~20h since the echo reading above. That is a THIRD
# way this prior gets defeated and it is neither of the two named here — not a
# parser returning 0, not a wrong constant shrinking the set, but the screen
# being a MOVING WINDOW that the corpus ages into in clusters. So PRINT THE AGE
# DISTRIBUTION, not just the count: a pile at threshold+1 says the population
# moved, whereas changed membership among the OLD nodes says content did. A bare
# "N of M" cannot separate those, and reading 3-of-18 against 2-of-8 as drift
# would send the next pass re-reading a parser that is right.
#
# CURRENT PRIOR — **the numerator and the member list live in the OWNER GOAL'S
# NOTE (g-115-5198), NOT HERE; the DENOMINATOR is not part of the prior. WHEN THIS
# PARAGRAPH AND THE NOTE DISAGREE, THE NOTE WINS** — it tracks the tree, this
# tracks the skill, and a copy kept here went stale, so none is kept: a stale
# prior sends you to APPEND a duplicate (near-miss 2026-09-11: all 5 already
# in g-115-5462). Grep the stop condition in the note FIRST. A stamp-bump exit
# defers a window, never fixes (`adoption-strategy-patterns` RE-ENTERED 09-20
# after 08-20's bump).
# Roster (all opened N/N, so the control passed in every row):
#   ROSTER ROWS 2026-08-11 .. 2026-08-18T01:4x (22 rows, 20,110 B) moved to world/readings/strategic-scan-readings.md — the roster is WHOLLY in that ledger now, together with the two rows named below. Prose further down cites these rows by date ("zeta's 08-13 buckets", "18 -> 26 in ~24h"); those resolve THERE, one hop. ADD YOUR BOX AS ONE ROSTER ROW IN THE LEDGER, NEVER HERE.
#   READINGS 2026-08-19T15:2x (3 of 32) AND 2026-08-20T12:4x (**2 of 31**) moved VERBATIM to world/readings/strategic-scan-readings.md (hot-path budget g-115-6470) — APPEND ALL FUTURE S2a READINGS THERE, NEVER HERE. Operational prior from the 08-20 reading: THE NUMERATOR FELL 3->2 for the first time in this roster, via a STAMP-BUMP EXIT (adoption-strategy-patterns auto-bumped by tree-front-matter-sync.py Layer A on a metadata-only edit; content_verified null, content still ~104d stale) — a fall is work OR a stamp artifact, indistinguishable in the count; discriminator = the exited member's front matter (last_updated_before_* / content_age_note / null content_verified), one read.
# A DENOMINATOR CAN GROW BY A NODE THAT WAS ALREADY PAST THRESHOLD — a FOURTH
# mechanism, and the paragraph below does not cover it. My histogram is zeta's
# 08-13 buckets +1 on every bucket PLUS an extra {41:1}. Aging cannot produce
# that: a node at 41d today was at 40d yesterday and was already eligible for
# zeta's 26. The node is `three-layer-model`. What I settled: its `.md` mtime is
# 2026-07-19, so it did NOT arrive as a recent write carrying a backdated stamp;
# and its trigger is `user_directive`, so it CANNOT move the numerator — which is
# why the prior held cleanly at 3 despite the denominator being off-by-one from
# pure aging. What I did NOT settle, and did not guess at: `capability_level`
# lives in the INDEX (`_tree.yaml`), not in node front matter, and that index is
# rewritten on every tree op (mtime 7 min before this scan), so it cannot
# attribute one node. Live candidates are an index reclassification into EXPLORE
# and cross-box index skew under the own-cloud read-through cache. PRACTICAL
# UPSHOT: do not reconcile a denominator by aging alone and conclude your parser
# is broken when the arithmetic misses by one — check whether a node ENTERED the
# capability class, which is an index event your node-file reads cannot see.
# COMPARE THE NUMERATOR AND THE MEMBER NAMES, NOT THE FRACTION. The earlier
# wording asked for the strict guard-1835 standard (reproduce numerator AND
# denominator AND membership) and that standard is UNMEETABLE here — it was
# written on a day when three boxes happened to measure within hours of each
# other. 18 -> 26 in ~24h with the members unchanged and the histogram reading
# {96:1,94:1,92:1,84:1,83:1,72:1,45:1,43:1,32:10,31:8}: the prior's 31d cohort of
# 10 aged to 32d and 8 more crossed the line. The denominator is a MOVING WINDOW
# the corpus ages into (see the paragraph above), so it is the one field
# guaranteed to differ between any two passes taken on different days — demanding
# it reproduce converts the control into a guaranteed false alarm, which is
# precisely the "stale prior reads as contradiction" failure this block exists to
# prevent. A changed NUMERATOR or a changed MEMBER NAME is signal; a changed
# denominator is a calendar. ADD YOUR BOX AS ONE ROSTER LINE; do not open a new
# prior paragraph.
# CONVERGENT-MEASUREMENT NOTE (merge-resolved 2026-08-12 by alpha; EXTENDED to a
# THIRD agent by bravo the same day, in a SECOND independent collision in this
# same block). The last three roster rows were written INDEPENDENTLY, hours
# apart, by zeta, alpha and bravo — none of us reading
# another's result, and each arriving here as a git conflict after separately
# noticing the denominator had moved. All three measured 3 of 26 with identical
# members, and bravo's age histogram came out byte-identical to alpha's
# ({96:1,94:1,92:1,84:1,83:1,72:1,45:1,43:1,32:10,31:8}) — so what agrees is not
# just the fraction but the entire distribution behind it, which is a far
# stronger claim than three matching counts. Keep all three rows; do not collapse
# them. And read the collisions themselves as signal: three agents rewrote this
# prior inside one day, so the block is being read and re-measured exactly as
# designed — the merge conflict is the COST of the control working, not churn.
#
# THE PRIOR DAY'S HISTOGRAM, kept because it PROVES the "calendar, not drift"
# claim above rather than asserting it (bravo): 2026-08-11 read
# {95:1, 93:1, 91:1, 83:1, 82:1, 71:1, 44:1, 42:1, 31:10}. Against today's,
# EVERY age advanced by exactly 1, yesterday's 31d cohort of 10 is today's 32d
# cohort of 10, and 8 further nodes crossed the line — so 18 of the 26 sit at
# 31-32d. Trigger buckets today (bravo, independently reproducing alpha's
# re-verify 8): re-verify 8, refresh 5, goal_execution 2, goal_completion 2,
# node_split 2, and one each of backfill / distill / decompose /
# tree-content-hardening / tree_growth / verification / deepen. Subtract the
# re-verify cohort per the paragraph below: **26 raw, 8 re-verify, 18 suspect** —
# derived independently here and equal to alpha's split.
#
# FOLDED 2026-08-11 (bravo): this block carried TWO paragraphs each
# labelled "CURRENT PRIOR", both stating the same 3-of-18 — inside a block whose
# own closing line is "it is the control, not a changelog". That is how a control
# becomes a changelog: every pass has a real measurement and no pass has a
# mandate to delete. The 2-of-8 rows further up are a deliberate exception — they
# are what made the 8 -> 18 jump legible. (guard-2462: a defect diagnosed in an
# instrument you just used is fixed in the executable instruction, not in prose.)
#
# ⚠ ONE DISAGREEMENT, LEFT VISIBLE RATHER THAN RECONCILED (guard-2879, guard-1835
# closing amendment): the size of the 31d cohort. zeta and bravo each measured
# **10** nodes at exactly 31d (bravo age histogram: {95:1, 93:1, 91:1, 83:1,
# 82:1, 71:1, 44:1, 42:1, 31:10}); foxtrot's row says FIVE and names five. The
# verdict — 3 of 18 structural — is IDENTICAL across all three, so this changes
# nothing, which is precisely why it is recorded instead of quietly fixed: a
# discrepancy that does not move the verdict still has to be visible. Do not
# correct foxtrot's count by inference; report your own and let the roster hold
# three data points.
# FOURTH POINT, and it is a re-read of the SAME cohort rather than a new
# opinion (alpha, 2026-08-12, opened 26/26): that cohort now sits at
# **32d and still numbers 10** (histogram {31:8, 32:10, 43:1, 45:1, 72:1, 83:1,
# 84:1, 92:1, 94:1, 96:1}), agreeing with zeta and bravo. Aging is what makes
# this stronger than a same-day fourth measurement would have been: the cohort
# carried its size across a day boundary, so 10 is a property of the corpus and
# not of one box's parse. Still do not overwrite foxtrot's row — a 3-1 split
# with a mechanism is worth more than a tidied table.
#
# READ THE RISE CORRECTLY, AND NOTE THE CLUSTER POINTS OPPOSITE TO THE ONE THIS
# BLOCK WARNS ABOUT. The 8 -> 18 growth was neither drift nor a widened net
# (STRUCTURAL_TRIGGERS unchanged since 2026-08-06, before every prior above): a
# cohort stamped ~2026-07-11 crossed the 30d line together. The same-age/
# same-trigger check exists because one decompose understates N children at once
# — but here the shared trigger is **`re-verify` on 8 of the 10**, content
# DELIBERATELY re-verified, so those dates are the most trustworthy in the stale
# list, not the least. A `stale_knowledge` signal raised off the raw 18 is
# therefore mostly wrong: raw age != drift *within* EXPLORE, one level below the
# g-115-1410 calibration that established raw age != drift *across* capability
# levels. Bucket by trigger and subtract the re-verify cohort — say the two
# numbers separately (bravo 2026-08-11: 18 raw, 8 re-verify, 10 suspect; alpha
# 2026-08-12: 26 raw, 8 re-verify, 18 suspect — the re-verify cohort is the
# SAME 8 and did not grow, so the entire 18 -> 26 rise landed in the suspect
# bucket, and a raw-26 signal is now MORE misleading than a raw-18 one, not
# less). Both fire `stale_knowledge` on `> 3` either way; the number you report
# is what decides whether the next reader chases 26 nodes or the right 18.
#
# THE GENERAL LESSON, because a stable prior invites the opposite error: a prior
# called "stable across three boxes" makes a CORRECT divergence read as a parser
# bug — the mirror of the failure the prior exists to prevent. Both directions
# are one discipline: explain the delta from the DATA (ages, triggers, cohort
# structure) before adjudicating it as drift or defect. A 4-of-N or 2-of-N next
# pass is unremarkable if the cohort ages out or a node is re-verified; quote the
# threshold you screened at, per the paragraph below.
#
# AND HERE IS HOW THE PRIOR GETS DEFEATED — I did this on the run that confirmed
# it. Screening at a hardcoded 60d instead of the configured
# `knowledge_staleness_days: 30` returns **1 of 6**, and 1-of-6 reads as
# perfectly consistent with 2-of-8 ("the set shrank; solver-v0-audits must have
# been updated"). It had not been. The two nodes a 60d screen drops are the two
# YOUNGEST — and one of them, `solver-v0-audits` at 42d, is STRUCTURAL, which is
# not luck: a structural stamp resets `last_updated` without re-verifying
# content, so understated nodes read younger and cluster at the young end of the
# band (guard-2805). The wrong threshold therefore deletes the highest-signal
# members while the opened/total control still passes cleanly. So a plausible
# story for why the prior disagrees is NOT a reason to accept the disagreement:
# re-read your own constant against the config FIRST (guard-2421 — the
# contradicting prior is the control, and explaining it away disarms it).
#
# KEEP THIS PRIOR CURRENT WHEN YOU MEASURE — it is the control, not a changelog:
# a count that drifts stale makes the NEXT correct pass read as a contradiction
# and sends it re-reading a parser that was right. Note the expected value moves
# when STRUCTURAL_TRIGGERS changes, so a rise can be a widened net rather than
# new drift; say which. Quote the THRESHOLD you screened at alongside the count —
# a bare "N of M" is not comparable across passes. If you hold no such prior,
# print the raw `last_update_trigger` block for 2-3 stale nodes and eyeball the
# shape before trusting any count. Do not report 0/N from a parser you wrote
# this turn without one of those two checks. (guard-2421, guard-1419, guard-1984.)
#
# ⚠ AND THE PRIOR IS WORLD-SCOPED, NOT UNIVERSAL — CHECK WHICH TREE YOU ARE IN
# BEFORE USING IT AS A CONTROL. Every count above was taken against ONE
# deployment's knowledge tree, and `world/` is a per-deployment EXTERNAL path, so
# the node keys and totals describe THAT world. BOX DOES NOT IMPLY WORLD: agents
# on the same hostname and kernel can screen entirely separate trees. Measured
# downstream 2026-08-12 — both node keys named in a written prior returned NOT IN
# INDEX there, having never existed in that world. An agent following guard-2421
# literally ("a fresh 0 CONTRADICTS a written prior — believe the prior and
# re-read") would have hunted a parser bug that was not there. These rows record
# hostname and kernel but NOT world. Record the world; treat a cross-world prior
# as no prior at all.
#
# FIVE THINGS THE DOWNSTREAM SERIES ESTABLISHED (back-ported + generalized
# 2026-08-23; the dated per-deployment readings stay in that world, per
# promotion-runbook "semantic carry, not byte carry"):
#  (1) SPOT-CHECK THE INDEX AGAINST THE FILES FIRST. A count taken through a
#      diverged `_tree.yaml` is a count of the INDEX (guard-668). One sweep found
#      35 of 211 nodes (17%) disagreeing with their own front matter, 30 with the
#      index NEWER — which HIDES staleness. True stale count was 20, not the 8-11
#      reported: 13 nodes were invisible to the very detector meant to find them.
#  (2) THE SCREEN'S PREDICATE IS NARROWER THAN THIS DOC. It reads
#      `node.last_updated` only, while `content_verified` is the TRUE content
#      date. A node with recent `content_verified` and an older structural
#      `last_updated` is a PERMANENT false positive. Do NOT bump its
#      `last_updated` to silence the screen — that falsifies the structural
#      history. Judge the EFFECTIVE count; a raw count drifts toward being a
#      measure of the predicate rather than of the tree.
#  (3) TYPE PREDICTS DRIFT BETTER THAN AGE (guard-680). Over one full cohort every
#      clean node was CITATION-OR-STRUCTURE and every node with real drift was
#      OPERATIONAL-STATE, while age separated nothing — triage operational-first.
#      But the PENDING/HELD/NOT-YET/DEPLOY phrase grep that normally earns its
#      keep there returned 5 hits and all 5 were FALSE on an external-article
#      cohort: it matched SUBJECT MATTER, not readiness ("deploy AI systems"; a
#      `source:` provenance line recording an HTTP 403, which will match on any
#      user-paste node forever). Read the matched LINE before believing a hit.
#  (4) BOTH ZERO-CASE CONTROLS ARE BLIND TO AN UNDERCOUNT. The opened/total check
#      and guard-2421's "a fresh 0 contradicts the prior" both aim at ZERO; a
#      WRONG NON-ZERO passes them cleanly. One pass reported 1 structural where
#      the answer was 2, having eyeballed triggers while sweeping for content
#      drift — the rarer trigger read as ordinary. THE CHECK: print the trigger
#      for EVERY stale node and diff that set MECHANICALLY against
#      STRUCTURAL_TRIGGERS. Never classify by eye while doing other work. A wrong
#      prior is worse than no prior.
#  (5) SAY WHICH KIND OF MOVE IT IS. A FALL can be a SHRINKING POPULATION (nodes
#      re-verified out) rather than improving freshness; a RISE can be an AGING
#      COHORT crossing the line together rather than new drift; a HOLD is neither.
#      Print the age histogram and trigger buckets, not just the count. And a LOW
#      count is not automatically a triage list — at stale=2 both survivors were
#      `content_verified` false positives and the honest effective count was ZERO.

# STRUCTURAL STAMPS CLUSTER BY EVENT — one decompose splitting a parent into N
# children understates all N at once (2 events accounted for 5 nodes that day). So
# check for a same-age + same-trigger CLUSTER rather than screening node by node.
IF understated:
    Output: ">> S2a: {len(understated)}/{len(stale_nodes)} stale nodes carry a STRUCTURAL last_update_trigger ({[n.key for n in understated[:5]]}) — their age is UNDERSTATED; fall back to content_verified / predecessor_research_date for true age. Look for same-age same-trigger clusters."

# S2a ATTACH AND STOP CONDITION: in core/config/strategic-scan-owned-signals.md § S2a, which
# SKILL.md Phase S2 reads, because a COMPUTED pass runs it too. Run it now, with the
# stale_nodes and understated above.
IF len(stale_nodes) > 3:
    signals.append({
        type: "stale_knowledge",
        description: "{len(stale_nodes)} EXPLORE-stage tree nodes not updated in {strategic_scan.knowledge_staleness_days}+ days ({len(understated)} of them structurally-stamped, so older than they read): {[n.key for n in stale_nodes[:5]]}",
        severity: "MEDIUM",
        nodes: [n.key for n in stale_nodes[:5]],
        understated_nodes: [n.key for n in understated]
    })

# S2b: Thin FRONTIER nodes -- structurally under-developed leaf stubs.
# CALIBRATION (g-115-1410): re-based from article_count to capability+leaf. The prior
# `article_count < 2` flagged 96% of nodes because article_count is structurally ~0 here
# (89% of nodes have 0 -- this tree's content lives in node .md bodies, not separate
# "articles"), so it measured the wrong thing. A leaf (no children) still at EXPLORE stage
# is a genuinely thin frontier stub. (The old `not in ("MASTER","EXPERT")` exclusion was
# also inert -- no such nodes exist.)
#
# ⛔ MEASURED POST-CALIBRATION 2026-08-17 (echo, `uname -r`
# 6.8.0-137-generic): **47 of 51 EXPLORE nodes flagged = 92.2%.** So the
# calibration succeeded in ONE direction and not the other, and the two halves
# point opposite ways — say both. It cut flagged VOLUME ~29x (96% of 1417 nodes
# -> 47) by re-basing the population onto EXPLORE, which is real. It did NOT make
# the predicate DISCRIMINATE inside that population: at 92.2% the `thin_knowledge`
# signal's `nodes[:5]` slice is an arbitrary 5 of 47, so it names no priority.
# Same non-discriminating signature the calibration was written to remove (S1,
# S2a 93%, S4a 88%, S4b 100%) — surviving one level down, which is why "it was
# calibrated" is not evidence it now discriminates.
# THE rb-245 CHECK PASSES — do NOT re-file this as a missing-field defect: same
# run, `children` is present on **1417/1417** nodes and truthy on **4 of 51**
# EXPLORE. The predicate reads a real field with a real value.
# What IS inert is the OTHER clause: `depth >= 2` is true for **51/51** EXPLORE
# nodes, so it excludes nothing and `children` alone carries the whole screen.
# That is precisely the shape g-115-1410 removed from S2a (`not in ("MASTER",)`
# excluding zero) — left in place here by the same calibration that removed it
# there.
# ROUTE NOTHING. The detector-calibration family g-115-4840 CLOSED SKIPPED (read
# 2026-11-23): file no 6th goal; report the share as an observation and attach a
# material change to g-115-14798 (WHY recorded here: S2a note; rb-7613, guard-1984).
thin_nodes = [node for node in node_list
              if not node.children
              and node.capability_level == "EXPLORE"
              and node.depth >= 2]  # under-developed leaf stubs

IF len(thin_nodes) > 3:
    signals.append({
        type: "thin_knowledge",
        description: "{len(thin_nodes)} EXPLORE-stage leaf nodes structurally thin: {[n.key for n in thin_nodes[:5]]}",
        severity: "LOW",
        nodes: [n.key for n in thin_nodes[:5]]
    })
```

## Phase S3: Aspiration Portfolio Health

> Axes 1/1b/2 and S3c come from Step 0.5; S3b stays yours every scan. This body is their by-hand fallback.

Beyond the precheck's pipeline depth check, look at the DIVERSITY and BALANCE
of the aspiration portfolio. A healthy portfolio has work across multiple
categories aligned with Self priorities.

```
# ⛔ `compact` HERE IS THE **BOUNDED SUMMARY**, AND THE TRUNCATION BIASES EVERY
# AXIS BELOW TOWARD "HEALTHY". S1 loads it via `load-aspirations-compact.sh`,
# which prints the path of `aspirations-compact-SUMMARY.json` — a budget-trimmed
# projection — NOT the full `aspirations-compact.json` sitting beside it.
# Measured 2026-08-13 (alpha, `uname -r` 6.8.0-137-generic):
# summary keeps **417** goals and omits **1638** (79.7% of the corpus), with
# `goals_omitted` set on 32 of 33 aspirations.
#
# THE BIAS IS NOT RANDOM — IT IS ANTI-CORRELATED WITH WHAT S3 MEASURES.
# The trim drops from the BIGGEST aspiration hardest: asp-115 alone accounted for
# **1373 of 1638 omissions (83.8%)**. So the projection flattens concentration by
# construction, and the same run read:
#     axis1 23.3% / axis1b 46.1% / axis2 64.4%  -> axis2 PASSES   (summary, n=399)
#     axis1 39.7% / axis1b 62.6% / axis2 80.1%  -> axis2 FIRES    (full,    n=2032)
# The full-store figures reproduce this box's own earlier same-day row
# (39.5/62.5/79.8, n=2023) to within noise, so the flip is entirely the source.
# A verdict that flips FIRES->passes is the dangerous direction: it retires the
# finding (guard-2499) and reads as the concentration resolving.
#
# THE LOADER IS HONEST, AND ON A BUSY FLEET YOU *DO* HEAR IT. It writes a
# `summary is BOUNDED: N of M eligible goals omitted` line to STDERR, inside the
# `STALE=1` BUILD branch only; on a cache hit the build is skipped, stderr is
# EMPTY, and stdout still hands you the summary path. That much holds.
# WHAT DOES NOT HOLD is the stronger claim this block carried until 2026-08-15 —
# "S3 runs long after the compact was built, so S3 ALWAYS runs on the cache hit
# and NEVER sees the warning." FALSIFIED (zeta, uname -r
# 6.8.0-137-generic, own-cloud, live fleet): two calls ~1 min apart BOTH carried
# the warning, and its counts INCREMENTED between them (1912 of 2132 -> 1913 of
# 2133), which is the proof it REBUILT rather than served cache. On a live fleet
# the store changes between any two calls, so `STALE=1` is the ordinary case and
# the build branch is what you actually get. The original reading was real but
# was one observation generalised into an ALWAYS/NEVER (guard-2849 class).
# SO: READ STDERR. It is the loudest signal available, it names the full path,
# and on this box it was the only thing that caught a bad portfolio read today —
# a top-level `compact.get("goals_omitted")` returned None because the compact is
# a LIST, so the in-band gate below was structurally unable to fire and its None
# printed as "not bounded". Stderr said 89.7% omitted.
# Stderr is a BONUS, never a substitute: it goes silent on exactly the quiet box
# where a cache hit IS likely, which is why the in-band check below stays
# mandatory — and note it is PER-ASPIRATION (`for a in compact`), not top-level.
#
# DO THIS — the evidence is IN-BAND, so no stderr and no second store is needed:
#   omitted = sum(a.get("goals_omitted", 0) for a in compact)
#   IF omitted: re-read the FULL corpus before computing ANY share below —
#     `aspirations-read.sh --source world --active` + `--source agent --active`
#     (the loader names the full path in its own stderr text: `aspirations-compact.json`).
#   Report which population you scored, and NEVER compare a summary-derived ratio
#   against a roster row measured on the full store — the rows above are all
#   full-store (n=1655..2032) and a summary run will look like a 40pp improvement.
# This lives in the INSTRUMENT rather than only in a guardrail because the ritual
# recomputes these axes every scan and would otherwise re-derive the artifact as a
# finding (guard-1984, rb-7613 — the same reason S1/S2a/S4a carry their markers).
active_asps = [asp for asp in compact if asp.status == "active"]
categories = {}
FOR EACH asp in active_asps:
    FOR EACH g in asp.goals WHERE g.status in ("pending", "in-progress"):
        cat = g.get("category", "uncategorized")
        categories[cat] = categories.get(cat, 0) + 1

# S3a: Concentration — THREE axes, because the single-category one is
# structurally unable to see this portfolio (g-115-5133).
#
# MEASURED 2026-08-09 (zeta, uname -r 6.8.0-136-generic; 1655
# pending/in-progress across 29 active aspirations, world+agent). Reproduces
# alpha's 2026-08-06 measurement 3 days later on a different box:
#   axis 1  max single category (framework-architecture)  660/1655 = 39.9%  PASSES
#   axis 1b prefix-grouped (framework-*)                 1118/1655 = 67.6%  PASSES
#   axis 2  max single aspiration (asp-115)              1376/1655 = 83.1%  FIRES
# THIRD BOX, 2026-08-10 (echo, uname -r 6.8.0-136-generic; 1731
# pending/in-progress across the SAME 29 active aspirations): 40.4% / 67.1% /
# 82.8%, 22 `framework-*` labels. Every verdict identical and every ratio within
# 0.5pp on a population 76 goals larger. So the axis-2 fire was a STANDING
# property of this portfolio then, not a moment (SUPERSEDED: method rule (2) below).
#
#   BOX ROWS 2026-08-13 .. 2026-08-18T22:2x (10 rows: FOURTH..THIRTEENTH BOX, plus
#   the 08-19/08-20 foxtrot FOLDS pointer, 15,575 B) moved VERBATIM to
#   world/readings/strategic-scan-readings.md (hot-path budget g-115-6977) — ADD YOUR BOX
#   AS ONE ROW IN THE LEDGER, NEVER HERE. Prose below cites those rows by date
#   ("1376 -> 1615 in four days", "the first same-box interval"); they resolve THERE,
#   one hop, exactly as the S2a roster pointer above already works.
#
#   THE FOUR METHOD RULES THOSE ROWS ESTABLISHED STAY HERE — they are operational
#   priors, not data, and each was paid for by a row that got it wrong first:
#   (1) `active_asps` and therefore `n` are PER-AGENT BY CONSTRUCTION (n = world +
#       THIS agent's private queue). Only world-aspiration ABSOLUTES (asp-115's) are
#       cross-box comparable. **This kills the SUBTRACTION too** — `non-115 = n - asp115`
#       differenced across boxes LOOKS like it cancels the per-agent part and does not;
#       it manufactured a "concentration accelerating on both terms" reading that was
#       purely zeta's smaller private queue. Derive nothing from a cross-box `n`,
#       deltas included; compare `n` only against a reading YOU took on YOUR OWN box.
#   (2) AXIS 2 FIRED IN EVERY ROW UNTIL 2026-10-29 14:07 (70.9%) AND NOT SINCE. A fire
#       continuing a run of fires is CONFIRMATION, not an S5 finding; a RE-CROSSING after
#       this run is read against the series first. A NON-FIRE IS A POPULATION READING,
#       NOT THE CONCENTRATION RESOLVING: quote absolute, share and candidate count.
#       Rationale (WHY axis 2 stopped firing): core/config/rationale/strategic-scan-concentration-series.md
#   (3) QUOTE THE ABSOLUTE AND THE RATIO, BOTH DIRECTIONS. A falling share is usually
#       DILUTION, not remediation (asp-115 grew while its share fell, repeatedly); a
#       rising share can be the same arithmetic in REVERSE on a shrinking denominator.
#       Neither direction is evidence on its own. Only a falling ABSOLUTE is necessary
#       for remediation — and it is not sufficient.
#   (4) DISAMBIGUATE THE CORPUS BY KEY-PRESENCE OR GOAL COUNT, NEVER BY SUMMING
#       `goals_omitted` — the key is ABSENT from the full compact, so the sum is
#       structurally 0 there and "full corpus" is indistinguishable from "field does
#       not exist here" (rb-245 class).

# DO NOT READ THE FALLING SHARE AS THE CONCENTRATION RESOLVING — the arithmetic
# says the opposite. asp-115 grew 1376 -> 1615 (+239) and `framework-*` grew
# 1118 -> 1264 (+146) in four days; NOTHING shrank. asp-115 still absorbed ~65%
# of all new goals. Its SHARE fell only because 65% is below its 83% standing
# share, so growth at that rate dilutes it while the absolute pile keeps rising.
# A share that falls purely by dilution is a denominator effect, not remediation
# — quote both the ratio AND the absolute delta, or the next reader concludes a
# problem is closing when it is still growing.
#
# ⚠ "NOTHING shrank" / "it has never fallen in any row here" ARE NOW FALSIFIED,
# AND THE FALL IS STILL NOT REMEDIATION — measured 2026-08-16T16:32 (echo,
# uname -r 6.8.0-137-generic, full corpus: `goals_omitted` absent
# on all 31, 2539 goals). Against this box's own ~12:4x row above: n 2140 -> 2045,
# **asp-115 absolute 1706 -> 1642 (-64)** — the first DECREASE in this roster —
# while the share ROSE 79.7% -> **80.3%** (39.6 / 62.3 / 80.3, 22 `framework-*`
# labels, 186 categories). Non-115 fell 434 -> 403, i.e. 7.1% against asp-115's
# 3.8%, so the smaller pool drained proportionally FASTER and the share rose on a
# shrinking base. Read that as the dilution arithmetic running BACKWARD, not as
# the concentration easing: a falling absolute is necessary for remediation and
# is plainly not sufficient, so the sentence above understated its own test.
# Cause is UNMEASURED — goals completing in the window is the obvious candidate
# and a compact REBUILD changing what it includes is a live alternative; do not
# assert either.
# TWO METHOD NOTES, both of which cost a reading if skipped. Record the compact's
# **mtime**, not your clock: this file was 4.5h stale at read time, so the row is
# a 16:32 snapshot and comparing it against a "now" reading silently mixes epochs.
# And a DECREASE is exactly as uninformative about RATE as an increase — this is a
# stock with invisible arrivals and drains (the same caveat felt-sense Phase 2
# carries), so a future row showing a rise has NOT reversed this finding.
#
# THE POPULATION DRIFTS UNDER YOU — a small delta on re-run is NOT a
# contradiction. Re-measured 6 minutes later in the same iteration: 1656 total,
# 662/1656 = 40.0%, 1120/1656 = 67.6%, 1377/1656 = 83.2%. Two of the extra goals
# were ones I filed myself between the two runs. Every verdict held, and the
# label shape held exactly (21 `framework-*` labels, 6 of them at <=2 goals). So
# compare VERDICTS and the ratio to two significant figures, not raw counts;
# only a swing that flips a verdict is evidence of anything.
#
# READ AXIS 1b's NUMBER BEFORE BELIEVING IT FIXED ANYTHING. Prefix-grouping is
# the cheapest remedy and it changes ZERO verdicts on the live population — it
# moves the reported figure from 39.9% to 67.6%, still 2.4pp under the 0.70
# threshold. It is included because the detector should measure the LANE rather
# than a fragment of it, not because it closes the gap. Adopting it alone would
# be guard-2499 exactly: converting a VISIBLY blind detector into an APPARENTLY
# fixed one with the blindness intact, retiring the symptom that would have
# prompted the next investigation. Axis 2 fired until 2026-10-29 (method rule (2)).
#
# DO NOT LOWER concentration_threshold TO MAKE AXIS 1b FIRE. 67.6% against 0.70
# is 2.4pp short, and moving the bar to reach it is guard-2950 (do not broaden a
# criterion to reach a threshold your count lands just under). Read the threshold
# from config at run time, never from this comment (guard-2805).
IF categories:
    total = sum(categories.values())
    IF total > 0:
        # --- axis 1: single category (unchanged; kept as the finest-grained view)
        max_cat = max(categories, key=categories.get)
        max_cat_pct = categories[max_cat] / total
        IF max_cat_pct > strategic_scan.concentration_threshold:
            signals.append({
                type: "concentration",
                description: "Work concentrated: {max_cat_pct:.0%} of pending goals in category '{max_cat}' -- other areas may be neglected",
                severity: "LOW",
                category: max_cat
            })

        # --- axis 1b: prefix-grouped category (framework-*, infrastructure-*, ...)
        # Categories fragment across sibling labels that name ONE lane. Measured:
        # 21 distinct framework-* labels, 6 of them holding <= 2 goals. Group on
        # the first hyphen segment so the lane is compared as a lane.
        prefix_counts = {}
        FOR EACH cat, n in categories.items():
            p = cat.split("-")[0]
            prefix_counts[p] = prefix_counts.get(p, 0) + n
        max_prefix = max(prefix_counts, key=prefix_counts.get)
        max_prefix_pct = prefix_counts[max_prefix] / total
        IF max_prefix_pct > strategic_scan.concentration_threshold:
            signals.append({
                type: "concentration_lane",
                description: "Lane concentrated: {max_prefix_pct:.0%} of pending goals under '{max_prefix}-*' across {count of labels with that prefix} distinct labels -- the single-category axis cannot see this",
                severity: "LOW",
                category: max_prefix
            })

        # --- axis 2: aspiration concentration (NEW — this axis had no check at all)
        # A portfolio can be perfectly spread across categories and still be one
        # aspiration wearing many hats. This axis fired until 2026-10-29 (rule (2)).
        # Same population S3 built `categories` from, so `total` is a valid
        # denominator for this axis too — do not re-derive a second total here,
        # or the two axes stop being comparable.
        # ⛔ NOT `g.aspiration_id` — absent from the compact (goals are NESTED),
        # so a literal read buckets all under None and prints a spurious 100%.
        # Rationale: core/config/rationale/strategic-scan-axis2-grouping-key.md
        asp_counts = {}
        FOR EACH (asp, g) in [(a, g) for a in active_asps for g in a.goals
                              if g.status in ("pending", "in-progress")]:
            asp_counts[asp.id] = asp_counts.get(asp.id, 0) + 1   # PARENT's id
        IF asp_counts:
            max_asp = max(asp_counts, key=asp_counts.get)
            max_asp_pct = asp_counts[max_asp] / total
            # THE THRESHOLD BELOW IS INHERITED, NOT CALIBRATED FOR THIS AXIS
            # (rb-7249). concentration_threshold was chosen for the single-CATEGORY
            # axis, whose distribution is fragmented across 21 labels. Aspirations
            # are few and coarse, so a HEALTHY portfolio's max-aspiration share sits
            # structurally much higher than its max-category share — the same bar
            # may be far too permissive here, or too strict. It was not load-bearing
            # at first measurement (83.2% cleared 0.7 comfortably), which is exactly
            # why the reuse could not show itself as wrong. If this axis starts
            # firing on portfolios a reader judges healthy, the fix is a PER-AXIS
            # threshold, not a nudge to the shared one.
            IF max_asp_pct > strategic_scan.concentration_threshold:
                signals.append({
                    type: "concentration_aspiration",
                    description: "Portfolio concentrated: {max_asp_pct:.0%} of pending goals in a SINGLE aspiration '{max_asp}' -- category spread says nothing about this axis",
                    severity: "MEDIUM",
                    aspiration: max_asp
                })

        # rb-4502: removing a false negative EXPOSES the next-layer gap. When
        # axis 2 fires and axis 1 stays silent, the finding is not "asp-115 is
        # too big" on its own — it is that the two axes disagree, and the
        # category axis is the one giving false comfort. Report both.

# S3b (Self priority coverage) stays in SKILL.md Phase S3.

# S3c: Portfolio health signal (consumed by evolve Step 2.75)
# Lightweight detection — evolve does the actual cleanup.
high_count = sum(1 for a in active_asps if a.priority == "HIGH")
high_pct = high_count / len(active_asps) if active_asps else 0

completed_unarchived = sum(1 for a in active_asps
    if all(g.status in ("completed","skipped","expired") for g in a.goals if not g.get("recurring"))
    and any(g for g in a.goals if not g.get("recurring")))

IF high_pct > 0.70 OR completed_unarchived >= 2:
    echo '{"priority_inflation":<true if high_pct exceeds 0.70>, "high_pct":<high_pct>, "completed_unarchived":<completed_unarchived>, "detected_at":"<now>"}' | wm-set.sh portfolio_health_signal
```

## Phase S4: Curiosity and Novelty Seeking (Intrinsic Motivation)

> S4a and S4b come from Step 0.5; this body is their by-hand fallback.

This is the "intrinsic motivation" engine. Rather than reacting to problems
(S1-S3), this phase proactively seeks novelty. It implements the agent's
drive to explore and discover, not just maintain and fix.

```
# S4a: Unexplored territory — RECALIBRATED 2026-09-06 (g-115-3996)
# Identify tree areas that have zero or minimal recent work.
#
# The old predicate set-differenced two DISJOINT VOCABULARIES (`node.key` tree
# keys MINUS free-text goal-category strings), so it measured vocabulary
# mismatch, not exploration: 88% flagged (zeta 2026-08-11), 83.3% = 60 of 72
# (echo 2026-09-06) — the non-discriminating signature g-115-1410 removed from
# S2a/S2b and left here. It now asks the question IN THE TREE'S OWN NAMESPACE
# (an L2 subtree nobody has touched), so no cross-namespace difference remains.
# Same run: 30.6% at 30d, 18.1% at 90d — every window a minority.
# An S4a fire is now a FINDING, not a confound; route it as S4b is routed.
# Do NOT re-derive this, re-tune the window, or "fix" it by token-matching
# categories to keys — measured, that flags almost NOTHING (guard-2499).
# Rationale (WHY subtree staleness; why token-matching was rejected; the
# traversal trap): core/config/rationale/s4a-unexplored-territory-recalibration.md
# g-115-4840 (the duplicate S4a/S4b pile; CLOSED SKIPPED, read 2026-11-23): this
# retires the DEFECT those goals describe, not the goals.
#
# S4b WAS the same family — RECALIBRATED 2026-08-30 (g-115-3853). Both the old
# predicate and the remedy that goal preferred admit ~100% of the corpus; the
# SAMPLE, not the metric, was the load-bearing half.
# Rationale (WHY category sampling + utilization_score_v2): core/config/rationale/s4b-cross-pollination-recalibration.md
#
# Window DEFAULTS rather than raising (guard-4654 promotion-coupling): S4a is a
# LOW observational signal, so a lagging config must degrade, never brick S4.
stale_days = strategic_scan.get("subtree_staleness_days") or (
             strategic_scan.knowledge_staleness_days * 3)   # 90d on this config
l2_roots = [n for n in node_list if n.depth <= 2]
# WALK DOWN VIA `children` — the summary carries NO `parent`, so a parent-chain
# walk silently collapses every subtree to its root (measured: all 72 size 1 on
# a 1576-node tree). POSITIVE CONTROL, print it: nodes reached == len(node_list).
subtree(k) = {k} | union(subtree(c) for c in node_list[k].children)
unexplored = [r for r in l2_roots
              if min(days_since(m.last_updated) for m in subtree(r.key)
                     if m.last_updated) > stale_days]

IF len(unexplored) > 3:
    signals.append({
        type: "unexplored_territory",
        description: "{len(unexplored)}/{len(l2_roots)} L2 subtrees untouched for {stale_days}+ days: {[r.key for r in unexplored[:5]]}",
        severity: "LOW",
        nodes: [r.key for r in unexplored[:5]]
    })

# S4b: Cross-pollination opportunities  (RECALIBRATED g-115-3853 — see above)
# An entry RETRIEVED many times but credited helpful almost never is the real
# transfer candidate: it keeps surfacing and keeps not paying off HERE. Pick
# `cat` = any category OTHER than max_cat; category is independent of age and
# of utilization, so the sample is no longer chosen by the variable scored.
# Thresholds and the pure core live in the script; `scanned` is the control.
Bash: py -3 core/scripts/scan-cross-pollination.py --category {cat}
result = parse the JSON
IF result.top is not None:
    signals.append({
        type: "cross_pollination",
        description: "Insight {result.top.id} from {cat}: retrieved {result.top.retrieval_count}x, scores {result.top.v2} on utilization_score_v2 -- retrieved often, credited rarely, so its value may lie in another domain ({result.candidates}/{result.mature} mature qualify)",
        severity: "LOW",
        insight_id: result.top.id
    })
ELSE:
    # A real negative, not a broken detector: mature == 0 means too young to score.
    Output: ">> S4b: no cross-pollination candidate in {cat} ({result.mature} mature entries scored, 0 qualified)"
```
