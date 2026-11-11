# Worker Loop: The Rare Branches

Read this when `.claude/skills/worker-loop/SKILL.md` sends you here with a `Read:` step. The skill
keeps the steps a worker runs on most cycles; the branches below run on few (a park, a merge
escalation, a hypothesis-evidence capture), so they live here, one `Read:` away, instead of in the
text every Body loads on every cycle (g-375-264). Run the section the skill named, as written, then
go on from where the skill sent you. Each section is the skill's own text, moved, not rewritten:
its phase numbers are the skill's, and THE PARK PROMPT stayed in the skill's Phase 0.5, because a
parked Body re-arms it on every re-entry. WHY each step is shaped as it is:
core/config/rationale/worker-park.md and core/config/rationale/worker-loop-phase-notes.md.

## Merge escalation (Phase -0.3)

`iteration-push.sh --no-push` printed "— ESCALATION REQUIRED (g-": a repeating CONFLICT (g-306-315)
or integrate DEFER on a dirty shared file (g-115-6934) never clears by retrying. It prints ONCE per
streak.
At entry: the output you branched on. Do not re-run `iteration-push.sh` here.

```
    IF headline "g-306-315" (content CONFLICT):
        Bash: bash core/scripts/worker-own-merge.sh start
        # rc=0 CLEAN → continue. rc=1 REFUSED. rc=2 RESOLVE → follow its output, git add, then
        # worker-own-merge.sh continue (rc=0 DONE; rc=3 fix+retry once; rc=1 resolve+retry).
        IF own-merge not fully resolved:
            Bash: bash core/scripts/worker-own-merge.sh abort
    IF not resolved by own-merge above, or headline "g-115-6934":
        board-post.sh … escalation merge-wedge,<g-id> body=paths,behind=N,host (guard-997)
        sq-013 → spark_capture WM; reducer Unblock.
    Never git-merge or clear files by hand outside own-merge.
    Do NOT stop the loop or re-escalate; once per streak.
```

## THE PARK SEQUENCE (Phase 0.5 rc=1; Phase 1 re-enters it)

The poll's JSON on stdout carries {verdict, reason, rc, consecutive_errors}: quote `reason` in the
stop message. At entry: that JSON (Phase 0.5) or your select-walk rows (Phase 1). Do not re-run the
poll.

```
# THE PARK SEQUENCE (rc=1 here; Phase 1 re-enters it on no eligible goal with its own reason and
# tags). Post FIRST, then park, record, arm, STOP:
#   Bash: py -3 core/scripts/body-manifest.py park --sid "$MIND_SID" --agent "$MIND_AGENT" --cause reducer-gone
#     `parked` = first park; `already-parked` = idempotent re-park, ORIGINAL parked_at preserved.
#     POST ON THE FIRST PARK ONLY (`already-parked` is the tell):
#   Bash: echo "<reason>, this Body PARKED awaiting reducer (re-poll on the park orbit)" \
#           | bash core/scripts/board-post.sh \
#           --channel coordination --type finding --tags reducer-stall,body-parked
#   Bash: python3 core/scripts/stop-reason-record.py --path worker-body-parked \
#           --reason "<the poll's reason field>" --agent "$MIND_AGENT"
#     NOT optional: without it the fleet sweeper emails the user this box is DEAD.
#   Bash: py -3 core/scripts/recovery_yank.py check --agent "$MIND_AGENT"
#     rc=0 = RECOVERY-YANK: recovery-gate.sh demoted the reducer, no user did
#     (g-357-51 part 3). ESCALATE ONCE per yank (escalated_before=false): post
#     the finding (tags recovery-yank,escalation), then
#     Notify the user about the recovery yank. (Check world/forged-skills.yaml
#     for a skill whose triggers match "notify the user" and invoke it with a
#     short subject and message. If no matching skill is registered, fall back
#     to a `participants: [agent, user]` goal via aspirations-add-goal.sh. Never
#     block on notification failure.) Then `--mark-escalated`. rc=1 (user-stop)
#     / rc=2 (none): park quietly.
#   Phase 0.5's FIRST park only (`parked`; never Phase 1's): Bash, run_in_background,
#     timeout 7200000 (the 30-min default kills it), nothing appended
#     (guard-1150), so the reducer's return wakes this Body (g-375-103):
#     py -3 core/scripts/body-manifest.py rejoin-wait --sid "$MIND_SID" --agent "$MIND_AGENT"
#   Tool (not Bash): ScheduleWakeup(prompt=<THE PARK PROMPT, in the skill's Phase 0.5>,
#     delaySeconds=3600, noop=false, reason="park re-poll")
# and NOTHING after it — that wakeup IS the auto-resume; a park turn that forgets to arm is
# indistinguishable from a close. DO NOT STAGE THE WM. Say PARKED, not "winding down". Fail-open: a
# failed post must never block the park. ON RE-ENTRY Phase -0 owns it: park-due, then the Phase 0.5 poll.
# THE PARK IS CAPPED at body-manifest.PARK_MAX_HOURS (60h), whichever trigger parked it: when
# `py -3 core/scripts/body-manifest.py park-expired --sid ... --agent ...` exits 0, stop re-parking
# and take the GENUINE close in Phase 1.
```

## Park awaiting supply (Phase 1, no eligible goal)

At entry: your latest select-walk rows; the `--decline` rows below come from them.

```
    Bash: py -3 core/scripts/body-manifest.py park-expired --sid "$MIND_SID" --agent "$MIND_AGENT"
  rc=0 (parked past the cap) -> GENUINE close. Record it, write the body-closing
  sentinel so the stop-hook (Phase-2B producer) marks this Body
  closed-pending-merge for the reducer to merge at generalize-down, then STOP on
  a Bash echo:
    Bash: python3 core/scripts/stop-reason-record.py --path worker-park-expired \
            --reason "parked <N>h (no reducer / no supply); cap reached" --agent "$MIND_AGENT"
    Bash: touch "agents/$MIND_AGENT/sessions/$MIND_SID/body-closing"
  rc=1 (not parked, or parked under the cap) -> run THE PARK SEQUENCE of Phase
  0.5, its park call as `park --supply-gap` plus `--decline <goal-id>=<why>`
  for each row of your latest view, released ones too. EXIT 5 = REFUSED, nothing
  parked: stderr names every open row — claim one, or decline it with a reason.
  Reason "SELECT returned no eligible goal; parked awaiting supply" plus the
  census line park prints, board tags `supply-gap,body-parked` (first park
  only), and the same 3600s wakeup as the LAST call.
```

## Hypothesis-evidence capture (Phase 3.65)

At entry: the goal you executed and the evidence it surfaced. Never invent a hypothesis to fill the
slot. hypothesis_id MUST name a real pipeline.jsonl record: check before writing.

```
Bash: echo '{"goal_id":"<goal-id>","hypothesis_id":"<YYYY-MM-DD_slug from world/pipeline.jsonl>","evidence_summary":"<what execution actually showed, in enough detail for the reducer to resolve from without this session>","surprise_level":<0-10>,"confirms_or_contradicts":"<confirms|contradicts|partial>","suggested_resolution":"<your read, explicitly NON-binding — the reducer runs the full protocol>"}' | bash core/scripts/wm-append.sh hyp_capture
```
