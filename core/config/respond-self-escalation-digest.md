# Respond Self-Escalation Digest (Step 5.0a, steps 0 to 4)

Referenced from `.claude/skills/respond/SKILL.md` Step 5.0a. Loaded on demand — only when
the directive IS a self-escalation (one of the four `escalation_type`s listed there), never
in the hot path. Moved word for word from the skill; the four kinds, the SKIP line, the
guard-33 anti-pattern comment and the guard-33 invariant stay in the skill.

```
    0. Domain-overlay precondition: the self-escalation transport
       (`world/scripts/self-escalation-register.sh` + the domain inbox-poll
       skill) is domain-supplied. If `world/scripts/self-escalation-register.sh`
       does NOT exist, guard-33 still holds --- do NOT self-authorize. Tell the
       user the action needs a confirmation this world cannot route
       automatically, file a participants:[agent, user] goal via
       aspirations-add-goal.sh, and STOP (skip steps 1-4).

    1. Register the escalation (mints the correlation-id, computes the 48h
       fail-closed timeout, appends an awaiting_reply record --- the store owner
       is the single writer):
         Bash: source core/scripts/_paths.sh && bash "$WORLD_PATH/scripts/self-escalation-register.sh" \
             --action "<human-readable action, e.g. graduate curriculum cur-02 -> cur-03>" \
             --escalation-type <curriculum-graduation|capability-unlock|scope-expansion|other> \
             --session "$MIND_SID"
       Parse the JSON: {correlation_id, outbound_subject, expires_at, action,
       body_correlation_line}.

    2. Email the user the decision-needed confirmation.
       (Check world/forged-skills.yaml for a skill whose triggers match
        "notify the user" and invoke it with:
          subject: <outbound_subject from step 1>
          message: a short body stating the action, its consequence, then
                   "Reply YES to approve or NO to deny.", and a FINAL line that
                   is exactly <body_correlation_line> from step 1 (the
                   redundant carrier the parser falls back to if the subject
                   token is edited).
        If no matching skill is registered, fall back to a
        participants:[agent, user] goal via aspirations-add-goal.sh. Never
        block on notification failure.)
       This notification send is an INTERNAL agent-to-principal message, NOT
       external outreach --- guard-12 / guard-29 per-send sign-off does NOT
       apply to it.

    3. Do NOT perform the escalating action this turn. It stays pending until
       the user replies. Resolution is automatic: the domain inbox-poll skill
       (the reply parser) runs on the next hourly drain and, when a reply carrying
       the correlation-id arrives from USER_EMAIL, sets the record to
       `confirmed` (YES) or `denied` (NO); 48h of silence -> `timed_out`
       (fail-closed DENY --- absence of approval is not approval, mirroring
       guard-12 / guard-29).

    4. In THIS response, tell the user you have emailed a confirmation request
       for the escalation and will proceed only on their YES.
```
