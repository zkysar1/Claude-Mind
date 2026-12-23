# /encode-session: Lane 1.6, Lane 2 and Lane 3

Read by `.claude/skills/encode-session/SKILL.md` on the full and `--quick` passes; `--at-stop` and `--relay` skip it. Lane, Phase and Step numbers, and "above" or "below", refer to that skill, from which this text moved verbatim (LLM-reduction item 63), so the passes that skip these lanes no longer load them.

### 1.6 Knowledge-Debt Sweep (E17; skipped --at-stop)

Chat-mode counterpart of `aspirations-consolidate` Step 2.25 — the resolver
for WM `knowledge_debt` entries filed by `/respond` (in an assistant-only
session nothing else consumes them, so they accumulate indefinitely). Runs
AFTER 1.1–1.5 so step 1 can see this pass's own edits. Co-located with
encoding rather than a top-level lane because it writes the same stores via
the same machinery.

```
Bash: bash core/scripts/wm-read.sh knowledge_debt --json
IF empty or null:
  Print: "DEBT SWEEP: no outstanding entries — skip."  → Lane 2.

Apply digest Section E's algorithm VERBATIM (HIGH-first, then oldest):
  auto-resolve only an attributable update (debt-attribution.sh, step 1)
  → null-key goal-routing (the MAJORITY shape; derive asp-<NNN> from the
    goal id; NEVER resolve null-key debt on age)
  → inline resolution when HIGH or sessions_deferred >= 2
    (block-form trigger, `type: debt-reconciliation` — see Lane 1.1)
  → durable-drop at ceiling 10: execution-diary BEFORE removal, and a
    HIGH debt at ceiling ALSO files a MEDIUM Investigate
  → self-filtered write-back via wm-set (wm-prune cannot reach this slot).

The digest is the SSOT — do NOT re-inline the algorithm here. The two
copies drifted once (digest said >=5 while this lane said >=2, and the
null-key lane existed only here; reconciled 2026-08-21).

Report:
  "DEBT SWEEP: {auto} auto-resolved, {inline} resolved inline,
               {carried} carried forward, {dropped} dropped of {total}."
```

**Cross-reference**: `core/config/conventions/encoding-triggers.md` E17 row;
`core/config/encoding-protocol-digest.md` Section E (algorithm SSOT).

## Lane 2: Out-of-Cycle Work (Maintain Cognitive Primitive; skipped --at-stop)

Inline completions that bypassed the goal pipeline get filed as Maintain goals
so the standard encoding pipeline runs on them per CLAUDE.md "Cognitive
Primitives".

```
For each substantive inline completion in this chat:
  # DEPLOYMENT-ROUTED DEFAULT (g-001-195). The framework-hygiene catch-all
  # aspiration DIFFERS PER DEPLOYMENT — one world's catch-all ID may be
  # retired or entirely absent in another — so a hardcoded ID here silently
  # mis-files (or errors on a retired/absent target) after every seed plant.
  # Resolve per-deployment, in order:
  #   1. current-focus aspiration (working memory) when set;
  #   2. else THIS world's catch-all per
  #      world/conventions/deployment-routing.md (the domain overlay owns
  #      the concrete asp ID + --source value; each world carries its own);
  #   3. else probe live aspirations (aspirations-read.sh) for the active
  #      framework-hygiene/maintenance catch-all. Do NOT guess from memory,
  #      and NEVER target a retired/archived aspiration.
  target_asp = current focus aspiration (from working memory) OR <this world's catch-all per deployment-routing.md>
  # origin_signal MUST come from the canonical list enforced by
  # core/scripts/origin-signal-gate.py. "user_directive" is the right value
  # when the user invoked /encode-session — that IS the directive.
  # aspirations-add-goal.sh reads JSON from STDIN (BODY="$(cat)" line 103);
  # positional JSON args are silently discarded. --source picks the JSONL:
  # world (asp-NNN in world/aspirations.jsonl) vs agent (agent-local
  # aspirations) — deployment-routing.md records which applies here.
  # Priority stays MEDIUM (cognitive-primitives map — Maintain is never HIGH);
  # Lane 4.1's title bar applies to every goal-filing call site in this skill.
  echo '{"title":"Maintain: <one-line summary of inline work>",
     "description":"Completed inline during chat session on <date>: <details>",
     "status":"completed",
     "completed_date":"<today>",
     "priority":"MEDIUM",
     "category":"<inferred>",
     "participants":["agent"],
     "origin_signal":"user_directive"}' \
    | bash core/scripts/aspirations-add-goal.sh --source <world|agent> <target-asp>
  Print: FILED MAINTAIN g-NNN-NN — "<title>"

If no inline completions: SKIP, no output.
```

## Lane 3: Unblock Re-probe (skipped --at-stop)

Did our chat-session work falsify any existing blocker's defer_reason?

```
Bash: aspirations-read.sh --blocked

# *** OUTPUT SHAPE (g-115-2847, 2026-07-21): the goal fields are NESTED. ***
# --blocked returns a flat LIST of WRAPPER objects, NOT goal objects:
#     [{"aspiration_id": "asp-NNN",
#       "aspiration_title": "...",
#       "goal": { id, title, status, defer_reason, blocked_by, ... }}, ...]
# So `row["id"]` is None for EVERY row — read `row["goal"]["id"]` instead.
# Observed failure: a naive parse printed 36 rows of "(no-id) | (none)" and
# would have silently concluded there was nothing to re-probe.
#     for row in rows:
#         g = row["goal"]; asp = row["aspiration_id"]

For each row in the returned list:
  g = row.goal
  Read g.defer_reason (and g.blocked_by — a goal can be blocked by EITHER an
    unmet defer_reason OR a blocked_by dependency list; only defer_reason is
    clearable here, blocked_by clears when its upstream goals complete)
  Determine goal.source: world if row.aspiration_id is a world aspiration,
    else agent.
  IF the conversation produced evidence that falsifies the defer reason
    (new file exists, infrastructure works, capability provisioned, etc.):
      # The clear sentinel is the literal string `null`, NOT "" (verified
      # 2026-07-27, cost one failed call). aspirations-update-goal.sh guards
      # its positionals with `[ -z "$VALUE" ]` and exits 1 on an empty string
      # ("Error: goal_id, field, and value are all required."); only `null`
      # reaches the parse_value branch that writes JSON null (script L130).
      Bash: aspirations-update-goal.sh --source <goal.source> <g.id> defer_reason null
      Print: UNBLOCKED <g.id> — defer cleared (falsified by <evidence>)
If nothing matches: print "No blockers falsified by this session."
# Beware keyword-only matching: filtering blocked goals by topic keywords
# ("session", "account", "key") over-matches badly — 25 of 36 rows matched an
# identity-work filter while none were actually falsifiable. Read the actual
# defer_reason before concluding relevance.
```
