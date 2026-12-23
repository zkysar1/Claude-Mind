# Respond Review-Findings Digest (Sub-step 7.5f, steps 2 to 6)

Referenced from `.claude/skills/respond/SKILL.md` Sub-step 7.5f. Loaded on demand — only
when step 1's detection there matched a signal (the reply was a review, audit or findings
list), never in the hot path. Moved word for word from the skill; 7.5f's purpose, the
reader-mode SKIP and step 1's signals stay in the skill.

```
2. Extract findings (max 5 per response — beyond that, the encoding
   value-per-write drops; the user can re-ask for specifics).
   For each finding:
     a. Classify into ONE of: bug | drift | code-smell | architecture | doc-gap
        (single-label, pick the most specific)
     b. Identify the relevant category from the file path (e.g.,
        `core/scripts/foo.sh` → infrastructure-architecture;
        `.claude/skills/foo/` → framework-skills; etc.)

3. For each finding, dedup-then-write to reasoning bank:
   a. Bash: bash core/scripts/lesson-dedup-probe.sh --subject "<finding>" --mechanism "<how it fails>"
   b. Scan its hits for semantic overlap with this finding
   c. IF an existing entry covers it:
      Bash: bash core/scripts/reasoning-bank-increment.sh <entry.id> utilization.times_helpful
   d. ELSE create:
      echo '<JSON>' | bash core/scripts/reasoning-bank-add.sh
      JSON shape (`id` and `created` auto-set):
        {
          "title": "Review finding: <one-line summary>",
          "type": "failure",                   // most review findings document a problem
          "category": "<category>",
          "content": "<finding body with file path + line ref if any>",
          "applies_to": "framework" if path under .claude/|core/, else "domain",
          "when_to_use": {
            "conditions": ["when modifying <file or pattern from finding>"],
            "category": "<category>"
          },
          "tags": ["agent-review", "user-requested", "<classification>"]
        }

4. For findings classified as PRESCRIPTIVE ("always check X before Y",
   "never call Z without W"), ALSO file as a guardrail:
   a. Dedup: the step 3a probe's guardrail hits
   b. IF covered: bash core/scripts/guardrails-increment.sh <guard.id> utilization.times_active
   c. ELSE create via guardrails-add.sh (same JSON shape as 7.5a feedback path)

5. For each unique file path mentioned across findings, file ONE
   knowledge_debt entry so the post-edit reconciliation lane (E2)
   fires the next time anyone edits that file:
   echo '<JSON>' | bash core/scripts/wm-append.sh knowledge_debt
   JSON shape:
     {
       "node_key": null,
       "reason": "review-finding: <file_path> — see rb-<id> from step 7.5f",
       "source_goal": "respond-step-7.5f",
       "priority": "MEDIUM",
       "created": "<today ISO>"
     }

6. Bash: echo '{"entry_type":"observation","content":"Step 7.5f review-findings: <N> rb entries + <M> guardrails + <P> debt entries from <K> findings"}' | bash core/scripts/execution-diary.sh append
```

Fail-open: append errors log to execution-diary but never block the response.

Note: this fires AFTER 7.5a/b/c/d. If 7.5a already created a rb entry for
the SAME finding (user shared an insight that the agent then expanded into
a review), 7.5f's dedup step skips the duplicate.
