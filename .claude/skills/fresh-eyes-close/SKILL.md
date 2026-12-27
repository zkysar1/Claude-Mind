---
name: fresh-eyes-close
description: "Use when a tier-2 goal needs its blocking close review — the INDEPENDENT adversarial review that produces the verdict artifact core/scripts/close-review-gate.py reads before allowing a close. Fires when close-review-gate.py REFUSES a close for want of an APPROVE verdict, when a peer sends a review request for a tier-2 goal, or when the user invokes /fresh-eyes-close directly. Runs four mandatory checks — requirements traceability, source fidelity (mechanised: every enumerated entity diffed verbatim), criteria adequacy, and an adversarial wrong-artifact probe — and writes APPROVE, APPROVE_WITH_NOTES or REJECT to world/audit-reports/close-reviews/<goal-id>.json. The reviewer MUST NOT be the closing agent. Distinct from /fresh-eyes-code (bug hunt on a named artifact set) and /fresh-eyes-review (portfolio + self meta-review): this one is close-time, goal-scoped, and BLOCKING."
user-invocable: true
triggers:
  - "/fresh-eyes-close"
  - "fresh eyes close"
  - "close review"
  - "close-review verdict"
  - "independent close review"
tools_used: [Bash, Read, Grep]
companion_scripts:
  - core/scripts/close-review-verdict.py
  - core/scripts/close-review-inputs.py
  - core/scripts/close-review-gate.py
  - core/scripts/q4-provenance-sample.sh
  - core/scripts/provenance-check.sh
  - core/scripts/commit-reachability.py
  - core/scripts/liveness-check.sh
conventions: [coordination, board, reasoning-guardrails, goal-schemas, aspirations]
minimum_mode: assistant
execution_history:
  total_invocations: 0
  outcome_tracking: []
---

# /fresh-eyes-close — Independent Blocking Close Review

Produces the verdict artifact the close-review gate reads. The gate
(`close-review-gate.py`, g-357-40) refuses a tier-2 close without an APPROVE
verdict; this skill is what writes one — or, more often and more usefully,
what writes the REJECT that sends the work back. That refusal is the gate's
check A, which runs only while `close_review_gate.enabled` in
`core/config/aspirations.yaml` is true or a run exports
`CLOSE_REVIEW_GATE_ENABLED=1`. Read that flag before telling anyone a close
will wait for a review: while check A is off it refuses nothing, so a tier-2
close with no verdict can land (g-306-790 did, 2026-12-19). The comment above
the flag records what must land before it is armed.

## Step 0: Load Conventions

`Bash: load-conventions.sh` with each name from the `conventions:` front matter.

## The one rule that makes this skill worth having

**The reviewer MUST NOT be the closing agent.** The gate enforces it
(`independence_defect` refuses an APPROVING verdict whose `reviewer` is the
closer, and refuses one that names no reviewer at all; a REJECT on your own
close is allowed — finding fault in your own work needs no independence, and
refusing it would suppress the record rather than the conflict), and the verdict path is
goal-keyed and world-scoped precisely so an independent party can write it.

Independence is the GATE's definition, not this skill's: the producer IMPORTS
`independence_defect` rather than reimplementing it, so a self-review is refused
at production time (`test_self_review_is_REFUSED_at_production_time`). Choose the
reviewer before assembling anything.

Independence order, per `coordination.md` Review Gate:

1. **A live peer agent** via the review-request lane — check with
   `bash core/scripts/liveness-check.sh --agent <peer> --json` and conclude a
   peer is unavailable only on `dormant` (never on `unknown`).
2. **A fresh-context subagent** when no peer is live. Always available, and the
   fallback solo deployments depend on.

A fresh-context reviewer is not a weaker substitute for the whole defect class
this gate exists for: the founding incident (coach g-012-02) was refutable from
the goal description alone. A peer additionally catches shared-prior blind
spots, which is why it is preferred where one exists.

## What the reviewer receives — and what it must NOT

Give the reviewer ONLY:

- the goal record: title, description, verification criteria, and every
  referenced source id **FETCHED TO ITS TEXT**
- the artifact paths
- the adversarial mandate below

FETCHED, not merely resolved (g-357-44). Naming a source is not reading one: a
citation this session never opened is DECORATIVE, and it is the shape that makes
a fabricated claim look sourced. An unresolved id is a hole in check 1 — resolve
it or record it as unreviewable. Burn the tokens; the user directive of
2026-08-31 asks for exactly that trade. Confirm each cited source was actually
retrieved rather than recalled, in one call ending with the two controls: a file
you just Read whole (positive) and an in-scope file NO ONE in the session has
Read (negative, g-378-18579):

```bash
bash core/scripts/provenance-check.sh --session-id "$MIND_SID" <source>... <positive> <negative>
```

Read its per-query lines, never the exit code: the negative makes it 1. Unless
the positive is RETRIEVED and the negative NOT RETRIEVED, the run proves nothing
(a line missing, wrong or unknown): run it once per query instead. A source not
RETRIEVED: go fetch it, do not reason from the citation. Keep `--session-id`: the
manifest is per-Body, so omitting it reads an agent-wide file a worker Body may
not have.

The manifest is keyed by the Body's session id, not by delegate (g-378-18579,
g-378-19964): a Read that a sibling delegate made in the same Body session is
recorded under that same id (context_reads.py run_clear docstring), so a RETRIEVED
from provenance-check or a q4 pass does NOT show that THIS reviewer read the
source. A fresh (non-fork) delegate has its own context window and shares only
the manifest. Measured 2026-12-24: a whole Read of the skill was refused "Already
in context" to delegates that never had it. So re-read each cited source
yourself, by range if a whole Read is refused, and say in the `--check` that a
hit may be a sibling's credit. Per-delegate scoping is NOT built:
MIND_SUBAGENT_ID reaches helper Bash calls (bash-agent-inject.py) but
context_reads.py does not read it, so no control shows a sibling's read
uncredited. The compaction half of g-378-18579 is named, not handled: a
compaction empties the manifest for every delegate of the session at once (next
paragraph), and nothing tells one delegate's compaction from another's.

Fetch each cited source with the Read tool, whole file, no offset or limit,
before the first q4 run. q4 credits whole-file Reads only (guard-6205): a ranged
Read stays flagged "retrieved ONLY IN PART", and a file opened with cat or sed
through Bash is not recorded at all (rb-12572). A compaction clears the manifest
(guard-6848 item 3): the next q4 then reports "provenance manifest unreadable or
empty" however well the artifact is cited, until one in-scope file is Read whole
again. After any compaction re-Read every cited source before the first q4 run.
A RETRIEVED negative means a wrong manifest (stale tracker, or the wrong
`--session-id`); pick it INSIDE the recorder's scope (core/config, .claude/skills,
world/knowledge/tree, world/conventions, core/scripts). The recorder never sees a
source saved under the session scratch dir (where
`close-review-inputs.py --out-dir` writes below), under `world/audit-reports` or
under `.claude/rules`, so provenance-check answers NOT RETRIEVED for it in every
path spelling even after a whole-file Read (measured 2026-11-12, g-374-2015;
guard-6848, rb-100530). That answer says nothing about
the manifest or about whether you read the source: record in the `--check` that
the checker cannot see the file, and let the claim-by-claim comparison against
the fetched text carry citations-MATCH for it.

Never hand over the executing session's context, reasoning, or narrative. The
review is worth exactly what its independence is worth, and a reviewer primed
with the author's account of why the work is correct is no longer independent. If
you cannot run this review without the executing context in view, escalate to a
fresh-context reviewer per the independence order above rather than proceeding.

Build the goal-record text and the artifact in one step instead of by hand (g-375-44):

```bash
py -3 core/scripts/close-review-inputs.py --goal <goal-id> --out-dir <your session scratch dir>
```

It writes `<goal-id>-source.txt` and `<goal-id>-artifact.txt` for check 2, and
`<goal-id>-note.txt`, the outcome_note alone, for check 1's q4 sample. It prints each own
commit's delivery verdict for check 1, lists the commits that only cite the goal, and
prints both commands ready to run. The artifact leaves out each commit's diff under the
agent-state directory, whose ids would swamp check 2, and is capped in size; stdout says
what was left out (g-375-124). Exit 5 means no commit names the goal, or none that does
changes anything outside that directory: add a deliverable that lives outside the repo,
such as a tree node, with `--include <path>`, and never stand another commit in for it.
It does not fetch the cited sources; that stays this section's job.
The three files are written with session ids, uuids, emails, host names and 10+ digit runs
replaced by `<class-N>` tokens, one mapping for all three (g-306-746); its `MASKED` line
counts them. Add a string the shapes miss with `--mask-literal`, and use `--no-mask` only when
a check needs the raw values. Exit 6 means the files did not scan clean: do not use them.

## The four mandatory checks

### 1. Requirements traceability — judgment, plus MECHANISED citations-MATCH and delivery probes
Every entry in `verification.outcomes` maps to concrete produced evidence.
**Quote the evidence.** An outcome you cannot quote evidence for is unmet, not
"probably fine", and a partially-met bar may not be narrated away (`guard-7517`).
An outcome the close DECLARES as `OUTCOME n: NOT MET — <gap>; deferred to <goal-id>`
is not narration. It is the sanctioned close when the remainder is that goal's own
work (`goal-schemas.md` § Closure Evidence Table, g-375-05; `guard-7517`, which
supersedes `guard-2541`). Pass it once the carrier is live and owns the gap. Fail it only when
the carrier is not live, does not own the gap, or THIS goal still has a step of its
own left, in which case it should have closed `blocked`.

Quoting a citation is citations-EXIST. This check is also citations-MATCH: for
each sampled claim, diff what the claim asserts against what the FETCHED source
actually says, and REJECT on contradiction. The sample is not yours to choose —
run it:

```bash
bash core/scripts/q4-provenance-sample.sh --goal <goal-id> \
  --artifact <artifact path> --source-file <fetched source> --json
```

It reports `missing-citation` (no source token), `decorative-citation` (cited but
never fetched this session) and `direction-contradiction` (the artifact asserts
A -> B where the source asserts B -> A). The last is the one a citations-exist
check cannot see, and the producer vetoes an APPROVE on it mechanically. Read
`clusters_total` beside `sampled_count`: a clean verdict over 2 of 40 clusters is
a thin one, and the reviewer says so.

With close-review-inputs.py, `--artifact` is its `<goal-id>-note.txt` and each
`--include`d file, as its first NEXT line prints them, never its `-artifact.txt`: commit
messages there cite nothing and diff headers name `a/` and `b/` paths no session can
fetch, so q4 fails that file whatever the closure says.

**Delivery is part of traceability** (g-375-107). Evidence that never reached the
target branch does not meet an outcome, and a closed goal is not a landed one
(`guard-4638`). Probe every commit the closure names, plus every commit the goal
id finds. close-review-inputs.py above already probes the second set: it fetches
the target and the worker refs first (its FETCH line; a stale origin/main reads
landed work as stranded, guard-5797), and each COMMIT line gives the verdict
(commit-reachability.py) and, for one not LANDED, `patch-equivalent-on-target`
(git cherry), then `content-on-target` (its changed lines in the target's files:
present, absent or partial:k/n) and `on-closer-head`, with its landing path below.
Probe a commit the closure names that the search missed the same way:

```bash
# Delivery probe. Read `verdict`, never the exit code: exit 0 only says it ran.
py -3 core/scripts/commit-reachability.py --repo <repo> --target-ref origin/main --sha <sha>
# A leading `-` means a patch-equivalent commit is on the target.
git -C <repo> cherry origin/main <sha> <sha>^
```

- Leave out a commit the search finds (its CITES lines) only when its message
  shows it is another goal's work that cites this id, as a precedent or a
  measurement source, and name it in the `--check` (`guard-3541`: read the
  citation context first).
- `LANDED` passes.
- Any other verdict is not yet a miss (`guard-3541`): a worker-ref carry lands the
  same change under a new sha. `patch-equivalent-on-target=yes` shows it on the
  target by patch, and `content-on-target=present` by content, since a carry may
  merge or adjust hunks. Either passes, and the `--check` says how. `partial` is
  not present: read the changed lines in `git show origin/main:<path>`.
- A commit on the target by neither test is STRANDED. Record a `--finding` naming
  the sha, the verdict, the containing ref and the landing path, and never write
  a plain APPROVE:
  - **APPROVE_WITH_NOTES** when something will still carry it: a worker carrier
    ref awaiting the reducer, a pushed branch or open PR, or `on-closer-head=yes`,
    a local commit the close's own push phase sends. A close-time review runs
    before that phase, so the close's own commit can be local-only for a few
    minutes (`guard-3541`).
  - **REJECT** when nothing will: `ABSENT`, or `STRANDED_LOCAL_ONLY` with
    `on-closer-head=no` on a branch no push phase sends. The goal then has a step
    of its own left undone.
  - A row `close-review-queue.py list` marks **STRANDED** is a worker closure whose
    sha has waited 36 h or more for origin/main to contain it (g-306-558). `list`
    holds a worker closure back until then, because 96 measured closures waited a
    median 5.2 h and 1 reached 36 h, so a STRANDED row is the exception. A carrier ref
    left unconsumed that long is no longer "something will still carry it", so do not
    write APPROVE_WITH_NOTES on that ground alone. Name the ref and the wait in the
    `--finding`, and make sure someone owns the carrier: a REJECT's `Fix:` goal does,
    and for an approval file an `Investigate:` goal with origin_signal
    `investigate:stranded-close:<goal-id>`, querying that signal first so a re-run
    files nothing twice.
- `INCONCLUSIVE` is not a pass. Re-run it, and if it persists record "delivery
  unverified" as a finding.
- A product-repo goal runs the same lines in its own clone, with its sanctioned
  branch in place of `origin/main`.

### 2. Source fidelity — MECHANISED, and the one that catches the founding class
Diff **every** enumerated entity in the description/source against the artifact,
verbatim. Do not eyeball this and do not count. Run:

```bash
py -3 core/scripts/close-review-verdict.py \
  --goal <goal-id> --reviewer <your-name> --closer <closing-agent> \
  --source-file <path to the goal description/source text> \
  --artifact-file <path to the produced artifact>
```

With no `--approve` or `--reject` it reports the diff and writes nothing
(exit 2) — that is the read-only probe. It reports `missing` (enumerated in the
source, absent from the artifact), `invented` (in the artifact, not in the
source), `counts_match`, and `substitution_signature`.

**`counts_match: true` beside a non-empty `missing` is how the founding incident
looked**: coach g-012-02 shipped 16 of 16 entities with 6 identities silently
substituted, and the count-based criterion went green. Read the diff, never the
count. Equal totals alone are not a substitution, though: a source's cited ids
often number the same as an outcome note's new evidence ids, so
`substitution_signature` fires only when every KIND (goal, guard, rb, hex ...)
holds as many ids missing as invented (g-375-58).

**There are TWO mechanical checks and they are complements** (g-357-44).
`source-fidelity` is the id-set difference — deliberately narrow, id-shaped
tokens only, because it shares its regex with the tier classifier and widening it
would drag ordinary prose into tier 2. `direction-fidelity` is the citations-MATCH
half from check 1. The trade-direction fixture shows why neither can cover the
other: for the claim "Miami sent the first-round pick to Denver" against a source
saying "Denver sent ... to Miami", `named_entities` returns the EMPTY SET for both
sides, so `source-fidelity` passes a claim that is exactly backwards — same entity
set, same citation, reversed relation. A record carrying only one of the two is
incomplete.

**A citation-only miss is ATTESTED; a target miss is a REJECT** (g-375-26). A
source often CITES ids it leans on — a prior goal, a guardrail, a precedent —
that the artifact was never asked to carry, and `source-fidelity` reports those
as `missing` exactly like a dropped deliverable. Attest each such id, with its
role, on the verdict call:

```bash
  --citation guard-NNN="the rule the fix follows" \
  --citation g-NNN-NN="precedent cited, not a deliverable"
```

Attested ids leave the veto, are recorded under `fidelity.citations_attested`,
and are stated in the findings. Attest only an id you verified is a citation: an
id the work had to PRODUCE is a target, and its absence is a REJECT however the
reason is worded. Attestation is REFUSED when the diff carries the substitution
signature, where a "missing" id may be a replaced identity. Short shas need no
attestation — a 7+ character hex prefix of a full sha on the other side is one
identity, resolved by the diff itself (`fidelity.sha_identity`).

### 3. Criteria adequacy — judgment
Construct one plausible **WRONG** artifact that would still pass the goal's
stated criteria, then test the real artifact for exactly that flaw. If you
cannot construct one, say so explicitly — that is a finding about the criteria,
and a strong one.

### 4. Adversarial mandate, including side-effects and scope — judgment
Your job is to find the reason this close should not happen. "I could not find a
defect" is a legitimate and valuable outcome, but it must be **asserted after
probing**, never arrived at by default.

Probe scope explicitly, not only correctness: files touched outside the goal's
scope, conventions broken, dead code left behind.

## Writing the verdict

**Prose goes in a file.** The shell expands a backtick pair or a dollar sign inside
double quotes before the script sees it, and a written verdict keeps what arrived.
Write the strings to a JSON file with the Write tool and pass `--text-json <file>`:
`{"check": [...], "finding": [...], "citation": ["<id>=<one-line role reason>"]}`
(any key may be left out). The strings are added to `--check`, `--finding` and
`--citation` unchanged. The command lines below show those flags for short literal text.

```bash
# REJECT — the normal outcome when any check fails
py -3 core/scripts/close-review-verdict.py \
  --goal <goal-id> --reviewer <your-name> --closer <closing-agent> \
  --source-file <source> --artifact-file <artifact> \
  --reject --finding "<what is wrong, specifically>" --write \
  --route-to-goal <world|agent>

# APPROVE — only after all four checks pass
py -3 core/scripts/close-review-verdict.py \
  --goal <goal-id> --reviewer <your-name> --closer <closing-agent> \
  --source-file <source> --artifact-file <artifact> \
  --approve --check "traceability: <what you verified, with each commit's delivery verdict>" \
  --check "criteria-adequacy: <the wrong artifact you constructed>" --write

# APPROVE_WITH_NOTES — the close is sound AND you have non-blocking observations
py -3 core/scripts/close-review-verdict.py \
  --goal <goal-id> --reviewer <your-name> --closer <closing-agent> \
  --source-file <source> --artifact-file <artifact> \
  --approve-with-notes --finding "<the non-blocking observation>" --write \
  --route-to-goal <world|agent>
```

Exit codes: `0` an APPROVAL written (`APPROVE` or `APPROVE_WITH_NOTES`), `3`
REJECT written, `1` refused (a failing fidelity diff under either approving
flag, self-review of an APPROVAL, `--approve-with-notes` carrying no
`--finding`, or a `--write` of a verdict holding identifiers), `2` no verdict
asserted or a malformed `--citation` (usage error).

Every written verdict carries `reviewed_at` (naive ISO-8601, UTC wall time).
Artifacts written before 2026-09-03 do not have it and were deliberately NOT
backfilled — inventing a timestamp on another reviewer's attestation is worse
than the gap — so treat it as optional when reading old rows. Since g-375-55 it
also carries the goal's `completed_by`, `completed_by_role` and
`completed_by_sid`, copied from the live goal record at write time, so the
lane's per-role pass rate survives the goal's archival or eviction; with no live
record they are absent and the producer says so. Older rows have them only where
g-375-84 backfilled them (marked `closer_backfilled_at`).

**Pick APPROVE_WITH_NOTES over a REJECT when the defects do not block the
close, and over a plain APPROVE when you have any.** It releases the close
exactly like APPROVE (`close_review_gate.RELEASING_VERDICTS`) and, unlike
APPROVE, it ROUTES its findings to the goal record. Before it existed the
binary forced a reviewer with a minor observation either to block sound work or
to drop the observation, because a plain APPROVE routes nothing.

Five refusals are deliberate and must not be worked around:

- **`--approve` is REFUSED when the fidelity diff is non-empty.** The machine
  may VETO an approval on its own evidence and may never GRANT one, so the
  label never asserts more than the predicate supports (guard-2564).
- **`--citation` is REFUSED under the substitution signature** (check 2 above):
  attesting a replaced identity as a "citation" would launder the founding defect.
- **Self-review is REFUSED** when `--closer` equals `--reviewer`. Producing the
  artifact anyway would only add a record the gate will reject.
- **The writer is stamped, not typed.** Every verdict carries `written_by`, the agent
  this session is bound to. On a goal that excludes readers (`not_by`, or the
  `independent-read` tag), an approval written by the closer's session, by an excluded
  agent's session, or by an unbound session is REFUSED: the gate's check C would not
  count it. Run the producer from the eligible reader's own session.
- **No verdict is invented.** Without `--approve` or `--reject` nothing is
  written, so "the reviewer did not say" stays distinguishable from "the
  reviewer said no".
- **A verdict holding identifiers is not written.** The goal's session ids, a uuid,
  an email or a 10+ digit run anywhere in it, `--check` and `--finding` included,
  refuses the `--write` and names the fields, never the values. Use the masked
  inputs and take the value out of your prose; `--allow-identifiers "<why>"` is for
  a value the record must carry, and records why.

`--check` and `--finding` are recorded verbatim in the artifact, and the
mechanical fidelity evidence is stored alongside the conclusion so a later
reader can recompute the verdict from the record itself (guard-3743) — the record
carries the source set, the artifact set, both directions of the diff, AND the
`direction` block with every directed pair from each side.

**Record all four checks in `--check`, whether each passed or failed. A check
that was not run must not be reported as one that passed.** `--check` is
`action="append"` and the string is stored VERBATIM — the producer does not parse
it, so there is no required `name:pass|fail` grammar. Write whatever a later
reader needs, and say plainly which checks failed.

## After a REJECT

The REJECT blocks the close — that is `close-review-gate.py`'s job and it is
already pinned. Route the defects so the work resumes rather than stalling:

1. `--route-to-goal <world|agent>` appends the findings to the goal's
   `progress_note` — a scoped call to `goal-field-append.sh`, the framework's
   one goal-field append writer. It fires on any WRITTEN non-APPROVE verdict —
   REJECT and APPROVE_WITH_NOTES: a plain APPROVE has nothing to rework and a
   dry run leaves no trace. Without it the defects live only in the verdict
   artifact, which nothing reads at claim time. The appended header names the
   verdict, so an APPROVE_WITH_NOTES is never announced as a block.
2. Leave the goal claimable — release rather than closing it.
3. Re-review after rework: the same command, a fresh diff, a new verdict.

The append marker is keyed on a digest of the FINDINGS, not the goal, so a
repeat of the same review is idempotent while a re-review that finds
DIFFERENT defects appends a fresh note. A goal-keyed marker would swallow the
second review — the case this routing exists to serve.

If routing fails the verdict still stands (the artifact is already on disk) and
the failure is printed as `ROUTING FAILED ... NOT annotated`. Do not read past
that line: an unrouted REJECT is indistinguishable from a goal nobody found
defects in. The producer has already retried lock contention by then, so re-route
with `--route-only` (same `--goal`, `--reviewer` and `--route-to-goal`, nothing
else): it routes your recorded verdict and writes none. Never re-run the verdict
command for this; it appends a second, identical verdict entry (g-375-85).
`--route-only` exits `0` routed, `1` nothing of yours to route, `4` still failed.

An APPROVE written for a superseded artifact is stale, not valid — re-run the
review after any rework rather than reusing the earlier verdict.

## Cost posture

Deliberate, per user directive: a tier-2 close spawns a full fresh-context
reviewer every time. **Tiering is the cost control** — tier 0 and tier 1 goals
skip this skill entirely and pay nothing.

## Verification

```bash
STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_close_review_verdict_producer.py
# The delivery probe block in check 1, run line by line on a fixture origin:
py -3 -m pytest core/scripts/tests/test_fresh_eyes_close_delivery.py
# close-review-inputs.py, which builds the check 1 and check 2 inputs:
py -3 -m pytest core/scripts/tests/test_close_review_inputs.py
```

## Chaining

- **Called by**: the user (`/fresh-eyes-close`); a peer's review request for a
  tier-2 goal; a Body whose close was refused by `close-review-gate.py`
- **Calls**: `core/scripts/close-review-verdict.py` (the producer),
  `core/scripts/liveness-check.sh` (peer availability)
- **Consumed by**: `core/scripts/close-review-gate.py` at the `do_verify`
  chokepoint in `core/scripts/iteration-close.sh`

## Return Protocol

See `.claude/rules/return-protocol.md` — the last action of any turn MUST be a
tool call, not a text summary. The terminal action of this skill is the `Bash`
call that writes the verdict (`close-review-verdict.py ... --write`), or, when
the review ends in a REJECT that must be routed, the `Bash` call appending the
findings to the goal's `progress_note`. Never end on a prose summary of the
verdict.
