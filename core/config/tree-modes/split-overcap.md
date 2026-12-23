<!-- /tree split-overcap: read by .claude/skills/tree/SKILL.md only when /tree split-overcap runs, directly or from the distill SHAPE FORK or /tree maintain's DISTILL step. Moved here verbatim from the skill (LLM-reduction item 414, 2026-12-22) so a load for another sub-command does not carry this body. /tree distill and decompose below mean distill.md and decompose.md beside this file. -->

## Sub-Command: /tree split-overcap <key> --boundaries "{##-heading}|{##-heading}|..."

Verbatim split of a node TOO BIG TO READ (the Read tool truncates it). The
mechanical sibling of `/tree decompose`: decompose is SEMANTIC clustering of a
readable node; split-overcap moves sections VERBATIM because you cannot
re-organize what you cannot fully read. Forged from gap-051 (g-115-3994) after
three hand-runs (directive-lane-compliance 07-29, directive-lane-series 07-30
x2); both predicted silent failure modes fired live in g-115-4069 and are
script- or checklist-blocked below.

```
# 0. PATH FORK (load-bearing — it decided the third live run; not hedging).
#    Boundaries are INPUT, never inferred. The mechanics generalize; the
#    BOUNDARY choice does not. If the node has NO natural partition key
#    (## sections per agent / per component), or cross-cutting content sits
#    NESTED inside one partition (an h3 fleet-level section inside one
#    agent's h2 — splitting on the h2 boundary would bury it in one shard),
#    this is a DISTILL, not a split — use /tree distill and STOP.
#    Decompose's coherence gate (rb-94) applies here unchanged.

# 1. MEASURE via a full Read's truncation notice — NEVER a byte/char
#    heuristic (guard-1478, guard-1422 clause 3). Normal trigger: crit3
#    oversized_append_grown from /tree maintain.

# 2. BACK UP — your OWN sha1-verified copy. Do NOT assume .history backs a
#    tree node (measured absent for tree nodes in the g-115-4069 run).
cp {node.file} agents/{agent}/temp/{key}-presplit-$(date +%Y%m%dT%H%M%S).md
sha1sum {node.file} {backup}   # must match before any surgery

# 3. SPLIT on the given boundaries, VERBATIM. Use RANGED Reads
#    (offset/limit) to move content the cap hides; moved sections must sum
#    to the original line count.

# 4. WRITE children (front matter each; kebab-case keys under the parent's
#    directory).

# 5. INTEGRITY DIFF (MANDATORY — silent failure mode #1: skipping it loses
#    rows with no error). MUST use the companion verifier, never an ad-hoc
#    identifier/header check — an identifier-level diff measured 0 orphans
#    of 18 while the content-level check found 2 whole sections missing
#    (g-115-4069):
py -3 core/scripts/tree-split-verify.py --original {backup} \
    --outputs {child1} {child2} ... {stub-or-index} [{archive}]
#    Decoration-tolerant, prints denominators ("lines=N missing=M").
#    exit 1 = content lost: STOP, restore from backup, re-split.
#    exit 2 (VACUOUS, denominator 0) is NOT a pass — fix the inputs.
#    exit 3 = unparseable front matter.

# 6. REGISTER children in _tree.yaml with ABSOLUTE paths — a relative path
#    raises 'not under any configured root' from the own-cloud lock backend
#    (guard-1331). Use the decompose batch shape (ONE tree-update.sh --batch
#    with set node_type interior + add-child per child + propagate) — that
#    exact shape IS the growth-log DECOMPOSE signature (g-115-3210).

# 7. STUB + PARENT RECONCILE (MANDATORY — silent failure mode #2: skipping
#    it leaves the parent instructing agents to append to the file just
#    emptied, which re-grows it within one fire; measured live).
#    a. Leave a stub/index at the old key so an existing --node read does
#       not return nothing.
#    b. Re-evaluate EVERY IMPERATIVE carried into the stub against the
#       post-split topology: verbatim is the right default for CONTENT and
#       the WRONG default for INSTRUCTIONS. Strike stale imperatives
#       ("append HERE") with a dated SUPERSEDED note — never delete
#       (provenance survives).
#    c. Update front matter (last_updated + last_update_trigger) on the
#       stub; the verifier deliberately excludes front matter + the H1
#       title, so THIS step owns their correctness.
```
