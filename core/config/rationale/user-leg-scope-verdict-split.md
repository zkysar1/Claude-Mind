# Rationale: the `undeclared` / `scope-unrecognized` verdict split

Referenced from `.claude/skills/aspirations-precheck/SKILL.md` Phase 0.5b.14
(reclaim lane P) and `core/scripts/audit-user-to-agent.py::_assess_user_leg`.
Why one verdict became two, and why the historical figures taken through the
old one cannot be read the way they are written.

## Why the split exists

`_assess_user_leg` returned `verdict: "undeclared"` from TWO branches:

- no `user_leg_scope` at all — the leg was never written down
- a scope declared but outside `VALID_USER_LEG_SCOPES` — written down, in words
  the grants table cannot key to

Those are different defects with **opposite remedies**. The first wants a
backfill. The second is already backfilled and wants vocabulary reconciliation.
The summary rendered both as *"cannot be re-derived until backfilled"*, so a
reader acting on it went and re-declared goals that were already declared.

guard-295 is the general form: a monitor's decision label is a CLAIM, and a
downstream consumer acts on it literally.

## The measurement that forced it (2026-09-07, g-001-595 fire 10, omni)

Of 10 goals the audit reported as `undeclared`, **0** were genuinely undeclared
and **10** were declared non-canonically. The label was wrong for 100% of the
bucket it was applied to.

Re-measured across the whole drop lane with the split in place: **39 of 39 goals
carry a `user_leg_scope` — 100%, zero blank.** `undeclared` 0,
`scope-unrecognized` 10, `grants.unkeyed` 0.

## Why the historical figures are an upper bound, not a measurement

`core/config/conventions/defer-routing.md` (§ "Both halves of the grant↔leg join were
measured empty") quotes "20 of 28 `[agent,user]` unscoped" (2026-07-29), and a
downstream copy of `.claude/rules/reclaim-routed-work.md` rule 4 also quoted "8 of 36 —
better, not fixed" (2026-08-19). Both were taken through the conflated verdict, which counted declared-but-non-canonical
scopes as never-declared. So they bound the backfill gap from above; they do not
measure it. Do not quote either as evidence of a declaration gap without
re-measuring against the split.

## What the residual actually is

Vocabulary coverage, on both sides of the join. `VALID_USER_LEG_SCOPES` held 7
values (`architecture-decision`, `commit`, `credential-grant`, `data-provision`,
`deployment-approval`, `new-resource`, `push`). The 10 live scopes on the queue
— `permission-grant`, `standing-stand-down`, `iam-policy-write`,
`outreach-send-approval`, `third-party-console-login`, `pricing-decision`,
`submission-approval`, `strategic-direction`, `user-account-edit`,
`web-app-contracts-page-out-of-band-attestation` — matched **none** of them.

That is not agents failing to declare. It is a vocabulary that does not span the
legs this domain produces. guard-886 names why it persists: a field whose only
validator runs in a downstream audit keeps collecting unusable values, because
the writer never learns at write time.

The mirror finding on the other table is `grants no goal can key to` — a grant
row whose scope head avoids the vocabulary carries real permission the audit can
never apply. Both are rule 4 (declare invalidations in machine-findable terms)
pointed at the two tables that must converge, and the convergence is now a
vocabulary problem on both sides rather than a declaration one.

## The regression the split can cause, and its guard

Post-split, `undeclared` is the genuinely-blank population and is routinely **0**.
A consumer that branches only on `undeclared` therefore prints nothing and the
finding vanishes — strictly worse than the wrong label it replaced. The Phase
0.5b.14 body branches on BOTH counts for this reason; keep it that way.

Suppression is safe by construction and should stay so: `_ACTIONABLE_VERDICTS`
is an ALLOW-list (`grant-covered`, `grant-qualified`), so a new verdict defaults
to never-suppressed. A deny-list would have swallowed `scope-unrecognized`
silently the moment it was added — guard-1802, a predicate narrower than the
population it must cover. `test_scope_unrecognized_is_never_suppressed_by_a_prior_refusal`
pins that shape.

## The `question` verdict (g-115-13149 u3d)

An owner question filed through `pending-questions-add.sh` is a goal with
`participants: [agent, user]` and `user_leg_scope: architecture-decision`, so the drop lane
joined it to the grants table. On 2026-10-24 all 12 of the lane's actionable goals were such
questions (each `grant-qualified`), five were refused by hand, and a question whose scope sat
under an UNQUALIFIED grant would have been recommended for DROP: the person being asked,
removed from their own question.

`_assess_user_leg` now returns `question` for it, directly below `deliberate` and above the
undeclared checks and the grant join. The slot is the point (guard-6943): any lower, a blank or
non-canonical scope still reads `undeclared`, or a covering grant still wins. The tag is
`pqg.is_question_goal` (the origin AND the writer's description marker; rb-5650, one predicate
for the writer and its audit), so a follow-up that shares the origin, or a goal that only quotes
the marker, stays an ordinary goal. `question` is outside `_ACTIONABLE_VERDICTS`: it is counted,
never a finding, and an older hand-recorded refusal row on a question goal is inert. Reclaiming a
question is lane Q, not this lane.

## The vocabulary extension (g-115-13450, 2026-12-08)

`VALID_USER_LEG_SCOPES` grew from 9 to 18 values. Why these nine, the candidates
left out, and what the change was measured not to move.

**What the census read.** The live queue (1,578 non-terminal goals in the world and
agent queues, read whole with `aspirations-query.sh --goal-status <s> --full` for each
non-terminal status: pending 544, in-progress 24, blocked 0, candidate 1,009,
decomposed 1; a first pass read only the first three and missed `candidate` and
`decomposed`, which the query's own refusal lists among the valid statuses) held 18
goals carrying `user`, all pending; the two statuses added held none. Eight declare a
scope, all inside the old nine values. Across every status 13 goals carry a
`user_leg_scope` at all: twelve non-terminal ones inside the old nine (the eight, plus
g-363-140, g-374-1194, g-374-1256 and g-350-433, none of which carries `user`) and one
completed goal, g-385-04, whose value is a sentence ("turn the DEV sequencer seat off
for the trial window and back on after it"), not a kind of leg. No non-terminal goal
carries a scope outside the old nine (`scope-unrecognized` 0). Ten carry no
`user_leg_scope` field at all (`audit-user-to-agent.py --output
json` drop lane: deliberate 4, keep 3, question 1, undeclared 10). The ten are the
same defect seen from the writer's side: the write path refuses a word outside the
set (guard-6104), so a leg that no value names is left blank instead of declared.
By my reading of each description, seven of the ten name a leg that one of the new
values names and no old value does: g-353-13653, g-363-403 and g-374-16903 (the
owner's direction, floor or choice of owner), g-363-400 (a per-send yes), g-374-2936
(an admin flag only the owner sets), g-115-16734 and g-378-17628 (an act on the
owner's own machine). Three I could not place without a judgment that belongs to the
goal's owner (g-363-404, g-374-2908, g-374-2942). None was backfilled here: keying a
goal is its owner's act, and a leg flattened to the nearest word was once recommended
for DROP of the user (g-115-4817: a permission gate keyed `commit`).

**Where the nine come from.** The production deployment's 2026-09-17 census, copied
into g-115-13450's description, listed ten consultancy-style scopes on 13 live goals
with a proposed class for each. It is twelve weeks old and was NOT re-measured: no
read path reaches that deployment's goal store from here (peer retrieval reads
knowledge, not queues). Four of the nine are corroborated by this world's queue today
(`strategic-direction`, `submission-approval`, `user-account-edit`,
`workstation-and-network-configuration`); five rest on the dated census alone
(`pricing-decision`, `product-positioning-decision`, `third-party-console-login`,
`repo-write-approval`, `standing-stand-down`) and are the first to question if a later
census finds no goal carrying them. The class of each is the one the description
proposed; the old nine keep the class they always had (not in DECISION_LIKE_SCOPES
meant not decision-like), now written down.

| value | class | why |
|---|---|---|
| `pricing-decision` | decision-like | a price or credit the principal sets: judgment is the deliverable |
| `product-positioning-decision` | decision-like | what the product claims to be: judgment |
| `strategic-direction` | decision-like | the principal's direction or floor; the name holds no decision, approval or grant, so only the explicit membership surfaces it |
| `submission-approval` | decision-like | a yes before an outbound artifact leaves |
| `third-party-console-login` | mechanical | hands in someone else's console |
| `workstation-and-network-configuration` | mechanical | an act on the principal's own machine or network |
| `user-account-edit` | mechanical | an edit to an account that only the principal may make |
| `repo-write-approval` | mechanical | a permission on a repository: hands, though the name says approval, so `is_decision_like` reads the class first for a recognized value |
| `standing-stand-down` | posture | an owner stance already decided; listing it as a question re-asks a settled one |

Posture has no routing consumer yet: /open-questions renders it like any non-decision
scope. The class is recorded so a router can be written against data.

**Left out, with the reason.** `principal-judgment-and-external-registration` (decision-like
in the description) is two acts joined by "and". Its registration half is
`principal-identity` (a filing made under the principal's identity), already in the set and
already decision-like; its judgment half names no act, because every decision-like value
is a judgment. A closed vocabulary lists kinds of human leg, and a goal that needs two
kinds is two legs. If the carrying goal is still open at the production deployment, its
owner can re-key it to `principal-identity` or split it; a later census naming one act
for the judgment half can add that token. `outreach-send-approval` (proposed 2026-09-16,
no carrier at the census) is not added: it is the same act as `submission-approval`, a yes
before an outbound artifact leaves, and a second spelling would split one kind across two
grant keys. Not covered either: approving a foreign-world goal before it runs (the injection
stamp, tree node `user-leg-scope-unfittable-populations`); 0 `g-xw-*` goals are open
today, so no live goal is waiting on it.

**What reads the set, and what moved.** (1) The write gates (`_validate_goal`, the CLI and
daemon update paths) now accept the nine and still refuse every other word; the daemon imports
the gate module's copy at module load, so a running daemon holds the old set until it
restarts. (2) `DEFER_SCOPES` and the `user-leg` and `grant` lanes of `gates/defer_scope.py`
import the set and grew 19 to 28 and 9 to 18; `classify` returns a token only through its
recognition patterns, none of the nine has one, so no free text classifies differently.
(3) `audit-user-to-agent.py` keys a grant when its head carries a vocabulary token as a whole
word: run before and after on the live queue and grants table, the keyed scopes, the 33
unkeyed grants and the promote lane read identically, and no verdict changed (the drop
lane read 18 goals then 17 because g-374-2908 moved from pending to in-progress between
the two runs). (4) `is_decision_like` now reads the class first: a recognized value is
never promoted by the free-text substring heuristic, which applies to values outside the
vocabulary only. A 48-case table (16 scopes by 3 titles) read the same before and after
except `strategic-direction` with a non-decision title, which flipped to decision-like, as
intended.

## Cross-references

- `guard-295` — a gate/monitor decision label is a claim a consumer acts on literally
- `guard-886` — a field validated only in a downstream audit keeps collecting unusable values
- `guard-1802` — a reclaim predicate narrower than the gate that creates its population
- `.claude/rules/reclaim-routed-work.md` rule 4 — declare invalidations in machine-findable terms
- `core/scripts/gates/user_leg_scope.py` — `VALID_USER_LEG_SCOPES` + its SYNC OBLIGATION
- `guard-6943` — a new branch in a verdict chain has exactly one correct slot (the `question` verdict's)
- `core/scripts/tests/test_audit_user_to_agent_drop_lane.py` — the two pinning tests
- `core/scripts/tests/test_user_leg_scope_classification.py` — one class per recognized value, and the name-versus-class case
- `g-115-4817` — the skipped design Idea whose note measured a flattened key recommending a wrong DROP
