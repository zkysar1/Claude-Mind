# Rationale: The Directive Receipt Is A Script

Referenced from `.claude/skills/aspirations-select/SKILL.md` (Phase 2.07 and its idle-agent path),
`.claude/skills/aspirations-all-blocked/SKILL.md` (Step B0) and `core/scripts/board-post.sh` (the typed-receipt
refusal). Why the acknowledgement of a directive is `core/scripts/board-ack-directive.sh` and not a post the skill
text tells the agent to type.

## Why a script, not a sentence in the skill
guard-7970 already said it: post no reply on a step whose `requires_action_by` names another agent, because a
step's own text can make any reply a hold. It lived only in the guardrail. The three places that post the
receipt each carried their own `echo "Acknowledged directive <id>" | board-post.sh ...`, none of them asked who
the directive was for, and on 2026-12-10 one agent posted twelve receipts in sixteen seconds, seven of them on
steps addressed to another goal's holder (the other five named that agent or nobody). A rule retrieved only when its category is queried does not stop a mechanical act that
never queries it; the predicate has to live in the code the act calls. One script behind three call sites also
means the sites cannot disagree.

## Why a decline marks the directive HANDLED
The ack read is `--unhandled-only`: a directive stays in `new_directives` until this agent has a HANDLED receipt
for it (g-115-5921). A reply with `--reply-to` writes that receipt as a side effect; a decline posts no reply, so it
writes the receipt itself with `board.py mark-read --kind handled`, the call the moot short-circuit already uses.
Without it every declined directive would come back on every pass.

Known consequence, not new: `apply_goal_done.disposition_verdict` counts any non-asker session's HANDLED receipt as
a disposition when the post addresses only a role-shaped name such as `<goal-id>-holder`. A non-holder's decline
can therefore satisfy that rule where its reply used to; the old reply wrote the same receipt.

## Why the addressee is resolved this way
`peer_surface.routing_tag_targets_agent` is what `goal-selector.py` calls for its honor banner, so the two
enforcement points agree on who a directive is for; it compares component-wise, never by prefix (guard-2860). It
does not know `<goal-id>-holder`, a role filled by whoever holds that goal: it reads the tag as an agent called
`g-...-holder` and answers no. That is the common case, not a corner. Over the 231 directives on the coordination
board in the 96 h to 2026-12-10, 150 carried a holder tag, 48 an agent or another role, 33 no addressee. The script
resolves the holder from the goal record's `claimed_by`, by agent and not by session, because the receipt is keyed
on the agent. A directive with no `requires_action_by:` tag is acked as before: board-post.sh stamps the author's
own name into every post's tags, so a bare name says nothing about the addressee (g-115-8827).
Any other name is read as `apply_goal_done.addressees_of` reads it: case is ignored, a session alias such as
`alpha-reducer` is its agent, and a role such as `review-seat` or `independent-reviewer`, which this script cannot
resolve to one agent, gets the ack. Whether `<name>-seat` is a seat or a role depends on the roster.

## Why what it cannot read gets the ack
Two errors are possible. Acking someone else's directive is the defect this fixes. Declining one that was this
agent's leaves its sender unanswered and, when it targets a goal, keeps the honor banner firing, which clears only
on a reply. When the script cannot tell (the directive or the holder's goal cannot be read, or the holder tag
carries an env qualifier) it keeps the behaviour that existed before. A goal id the store cannot find exits 1 as
"not a verified absence", so it reads as unknown and never as "no holder".

## Why board-post.sh refuses the typed receipt
The script landed and the three skill sites were changed to call it, and typed receipts kept arriving: on
2026-12-12 one long-running session posted 15 bare receipts after the change had reached its checkout, and its
transcript shows no call to the script. A session keeps the skill text it loaded until it reloads the skill, so a
change to skill prose reaches a running session late or never. It is the class of rb-101728: an enforcement that
lives in one compose path does not reach posts written by hand. board-post.sh is the path every typed post takes and
it runs fresh on each call, so a check there reaches every session on its next post, and its refusal names the
script to run. It refuses only a body that is the bare receipt and nothing else, with a full stop or without, the
shape consumers read as a receipt (guard-3038); a reply that says more goes out as before. The script marks its own
call with `BOARD_ACK_RECEIPT_BY_SCRIPT=1`. The marker is a convention, not a lock: anyone can set it. That is
enough here, because the failure it closes is a session following old text, not one evading the check.

## Cross-references
- guard-7970 — no reply on a step addressed to another agent; guard-3038 — the receipt keeps the exact shape its
  consumers admit; guard-1310 — the honor banner this must not silence for a directive that was this agent's
- g-115-5921 — SHOWN vs HANDLED receipts; `core/config/conventions/board.md` § Read receipts
- `directive-honor-addressee-set.md` — the sibling rationale for who a directive is directed at
- `.claude/skills/aspirations-select/SKILL.md` Phase 2.07 — the consumer of this rationale
