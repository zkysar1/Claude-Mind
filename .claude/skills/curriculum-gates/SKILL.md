---
name: curriculum-gates
description: "Evaluates all graduation gates for the agent's current curriculum stage and promotes to the next stage if every gate passes. Gates include metric_threshold, count_check, log_scan, and command_check types. Use whenever /aspirations-consolidate hits session end, /aspirations-evolve runs a mandatory evolution pass, or the agent completes enough goals to plausibly graduate. Promotion unlocks new capabilities (self-edits, forge-skill, parallelism) per curriculum.yaml."
user-invocable: false
triggers: [curriculum, graduation, stage-promotion, gate-evaluation, developmental-stage, cur-stage]
conventions: [curriculum]
minimum_mode: autonomous
revision_id: "skill-bootstrap-curriculum-gates-871349"
previous_revision_id: null
---

# /curriculum-gates — Curriculum Gate Evaluation & Promotion

Evaluates all graduation gates for the agent's current curriculum stage.
If all gates pass, promotes the agent to the next stage and logs the promotion.
Called by `/aspirations-consolidate` (session end) and `/aspirations-evolve` (evolution cycle).

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Step 1: Run the Gate Pass

```
Bash: bash core/scripts/curriculum-gate-run.sh --lines  # gate table + verdict sentence, then the JSON
```

`curriculum-gate-run.sh` evaluates the gates, prints them, and when every gate
passed walks the guard-33 state machine over
`<agent dir>/session/pending-escalations.yaml` (the escalation store IS the
state machine: `awaiting_reply -> confirmed | denied | timed_out`; the newest
record with escalation_type `curriculum-graduation` and `-> {to_stage}` in its
action decides):

| verdict | what the script did |
|---|---|
| `not_configured`, `terminal`, `not_ready`, `no_next_stage` | nothing to promote; `not_ready` lists the remaining gates |
| `promoted` | the record was `confirmed`: ran `curriculum-promote.sh`, appended the evolution-log entry naming the confirming correlation id, and queued a `sensory_buffer` observation of the capabilities now on (fail-open) |
| `promote_blocked` | confirmed, but `curriculum-promote.sh` refused; the reason is in `lines` |
| `awaiting_reply` | the request is out; deferred, not re-sent |
| `denied` | the user said NO; never promoted, never re-asked (the user re-opens by removing the record) |
| `transport_missing` | the world has not wired `self-escalation-register.sh`; deferred (fail-closed, never a direct promote) |
| `read_failed` | an evaluate/status read failed, or the store exists but could not be listed; deferred, nothing registered, exit 1 |
| `registered` | never asked or `timed_out`: registered a new request; `notify` holds the message to send (Step 2) |
| `register_failed` | the register call failed; deferred, exit 1 |

`--dry-run` walks the same machine without promoting, logging, queuing or
registering (verdicts `would_promote`, `would_register`).

A curriculum promotion is a **capability-unlock self-escalation**: it unlocks
gated capabilities (self-edits, forge-skill, parallelism) and can REVERSE a
prior resolved self.md decision. guard-33 forbids the agent self-authorizing
it, so this is the autonomous-origin counterpart of `/respond` Step 5.0.
Autonomous mode never blocks on the user: the pattern is **register + DEFER**,
and the promotion applies on a LATER run once the domain inbox-poll skill has
parsed the user's YES. Protocol: `world/conventions/self-escalation-confirmation.md`.
This chokepoint is the SOLE promotion call site, so it covers every caller
(`/aspirations-consolidate` Step 8.6, `/aspirations-evolve` Step 10,
`/aspirations-precheck` Phase 0.5i — g-115-1801). self.md evolution is NOT
routed here (guard-380: notify-after).

## Step 2: Send the Confirmation Request (verdict `registered` only)

```
IF verdict == "registered":
    Notify the user about the curriculum-graduation confirmation request.
    (Check world/forged-skills.yaml for a skill whose triggers match "notify
     the user" and invoke it with category, subject and message exactly as in
     the script's `notify` object. The message's FINAL line is the register's
     body_correlation_line, the carrier the reply parser falls back to: send
     it unchanged. If no matching skill is registered, fall back to a
     participants:[agent, user] goal via aspirations-add-goal.sh. Never block
     on notification failure.)
    This send is an INTERNAL agent-to-principal message, NOT external outreach
    -- guard-12 / guard-29 per-send sign-off does NOT apply to it.
```

**guard-33 invariant (MUST NOT weaken):** the promotion (`curriculum-promote.sh`)
runs ONLY in the `confirmed` branch --- i.e. only when a pending-escalation record
for THIS graduation has reached status `confirmed`, which requires an
email-round-trip YES from USER_EMAIL (a tracked, non-agent-writable channel).
No code path may call `curriculum-promote.sh` outside that branch. A timeout is
treated as DENY (fail-closed); absence of approval is never approval (mirrors
guard-12 / guard-29).

## Chaining

- **Called by**: `/aspirations-consolidate` (Step 8.6), `/aspirations-evolve` (Step 10)
- **Calls**: `curriculum-gate-run.sh`, which calls `curriculum-evaluate.sh`,
  `curriculum-status.sh`, `curriculum-promote.sh` (ONLY in the `confirmed`
  branch --- guard-33), `wm-append.sh`,
  `evolution-log-append.sh`, `world/scripts/self-escalation-register.sh` and
  `pending_escalations.py list`;
  then the notification forged skill (decision-needed confirmation request)
- **Reads**: `agents/<agent>/curriculum.yaml` (via scripts),
  `agents/<agent>/session/pending-escalations.yaml` (escalation state machine)
- **Writes**: `agents/<agent>/curriculum.yaml` (gate_status update),
  `agents/<agent>/curriculum-promotions.jsonl` (on promotion),
  `agents/<agent>/session/pending-escalations.yaml` (via
  self-escalation-register.sh, on first ask)
- **guard-33 enforcement**: promotion is gated behind an email-round-trip YES
  resolved by the domain inbox-poll skill (reply parser + expire-sweep).
  Protocol: `world/conventions/self-escalation-confirmation.md`. This is the
  autonomous-origin counterpart to `/respond` Step 5.0.

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
The terminal action is the script's `--lines` call, or the
notification call when a request was registered. Never end with a text
summary of gate status.
