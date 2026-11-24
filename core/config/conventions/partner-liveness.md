# Partner Liveness — signals, verdicts, and the corroboration protocol

Mechanism reference behind `.claude/rules/check-team-state-before-silent.md`.
The rule keeps the imperatives (probe first; 6h threshold; conclude silence
only on `dormant`; a stale `last_active` is ambiguous and obliges the two-branch
tree). This file carries the WHY and the evidence: what each `liveness-check.sh`
verdict means and where its value came from, the one known fresh-signal false
positive, the two-branch corroboration protocol with its code shape, the
2026-07-14 incident in which the rule's own canonical signal was wrong by 59
hours, and the code consumers wired to the verdict. Loaded on demand
(`load-conventions.sh partner-liveness`); moved out of the rule on 2026-08-17
under g-115-6581 (context-window diet — the rule loaded ~15.6 KB on every turn
of every agent).

## 1. `liveness-check.sh` verdicts and provenance

Preferred probe (multi-signal, cross-box-safe — g-115-2149):
```bash
bash core/scripts/liveness-check.sh --agent <partner> --json
```
Returns `alive` | `dormant` | `unknown` | `retired`. It reads `last_active` (daemon-routed)
AND, when that looks stale, re-reads the partner's team-state shard FRESH from the
AUTHORITATIVE store rather than the local mirror, and compares the `last_active`
VALUE inside it. This defeats the read-side lie where the daemon composes team-state
from a STALE LOCAL shard mirror (`_team_state.load_rows` reads shard files locally
with no re-fetch from the authoritative store), so a busy partner whose fresh
heartbeat already reached the authoritative store reads as days-stale on every OTHER
box (observed 2026-07-14: a partner's live `last_active` age was 6.5 days on this box
while its shard had been pushed 2 minutes earlier → verdict correctly `alive`, and
still `alive` under the value-based read, since a working partner's authoritative
`last_active` is fresh too).

**"Read from the authoritative store" is now VERIFIED, not assumed** (g-306-138,
2026-08-03). The underlying `_team_state.read_shard_authoritative` fails open to the
LOCAL MIRROR — on a non-own-cloud backend, a backend-init error, a read error, or an
empty document — and used to return a bare row that could not say which layer produced
it (guard-1753@ayoai-mind). So a transient store error against a partner whose mirror was pulled
recently but has since DIED produced verdict `alive` with a reason asserting "the local
mirror lagged", about a value read FROM that mirror: a false ALIVE reached through the
error path. The read now carries provenance, and a mirror-sourced value degrades to
`unknown` instead of promoting to `alive`. The CLI surfaces it as
`authoritative_last_active_provenance` (`authoritative` | `local-mirror` | `none`; null
on the fast path, which short-circuits before any store read) — so when a verdict hangs
on that signal you can now SEE where the value came from rather than trusting the reason
string. On a `local` backend the local file IS the store of record, so it correctly reads
`authoritative`, not `local-mirror`.

**The shard OBJECT's write time is NOT a mind-liveness signal, and the helper no
longer treats it as one** (g-306-132-e, 2026-08-03). Under the Mind/Body split any
BODY on that box can write the shard while the MIND is dead, so a fresh object proves
only that *something on that machine wrote* — not that the agent is running. When the
object is fresh but the authoritative `last_active` VALUE is stale, the verdict is
`unknown`, never `alive`: the two signals disagree and neither settles it. Note the
fail-safe direction is preserved in BOTH directions — a body write must not make a
dead reducer read `alive`, and it must not make a live agent read `dormant` either,
which is why the disagreement resolves to `unknown` rather than to the other verdict.
Conclude silence ONLY on `dormant`; `unknown` means the fresh signal was unreadable
or contradicted — do NOT conclude dormant on `unknown`.

`retired` (g-115-3702) means the agent is DECOMMISSIONED, not merely quiet —
its shard carries a retirement tombstone. Do not route work to it, do not
wait on it, and do not file a "partner silent" finding about it; it is not
coming back unless someone revives it (a heartbeat newer than `retired_at`
un-retires the row automatically). This verdict exists because retirement is
a tombstone rather than a delete: the shard SURVIVES and keeps getting
written, so the freshness signals alone reported a decommissioned agent as
`alive` indefinitely — and the retirement write itself refreshed that signal,
making a just-retired agent look MORE alive. Measured on the `meta-tiebreaker`
phantom: `retired_at 17:08:19`, authoritative-store push `17:08:20`, verdict
`alive` 2.8h later. Note `retired` is deliberately NOT `dormant`: consumers
that act on dormancy (goal-selector's `_liveness_confirms_dormant`) see False
and keep goals routed, which is the fail-safe direction.


Underlying raw signal (what the helper wraps; use directly only when you just
need the pushed snapshot value, not a liveness verdict):
```bash
bash core/scripts/team-state-read.sh --field agent_status.<partner>.last_active --json
```

## 2. The signal is asymmetric — the one known FRESH false positive (guard-3604@ayoai-mind)

A **FRESH** `last_active` (within threshold) IS positive evidence of life; that
direction is sound and is the fast path — with ONE known false-positive
generator (guard-3604@ayoai-mind): a CROSS-AGENT `in_flight` clear (fleet-police duty,
`team-state-clear-in-flight.sh`) bumps the CLEARED agent's
`last_active`, so a freshly-policed DORMANT peer reads `alive` for up
to the full 6h window. Measured 2026-08-13 on echo: `dormant` at age
419min → `alive` at age 1.8min twenty minutes later, `row_updated_by`
naming the clearer, echo not having woken. The bump is DELIBERATE — do
not fix it by removing the stamp (shard merges are whole-snapshot LWW
on `last_active`, `coordination_merge.merge_team_state_shard`, so an
unstamped pop loses the merge and RESURRECTS the cleared claim). It is
also self-concealing: the fresh reading short-circuits liveness-check's
fast path BEFORE any authoritative store read
(`authoritative_last_active_provenance: null` is the tell). So when a
fresh `last_active` follows a known or suspected cross-agent clear — a
coordination-board correction names the peer, or the shard's
`row_updated_by` is not the row's owner — do NOT stop at the fast
path: read a signal with an INDEPENDENT writer from the authoritative
store (`execution-diary.jsonl`, `working-memory.yaml`), per rule 6
Branch 2 and guard-3604@ayoai-mind action item 4.

A **STALE** `last_active` is **NOT** evidence of death. It is *ambiguous*,
because a stale value has two causes that look identical from outside: the
partner is idle, **or the partner's heartbeat writer is broken while the partner
keeps working.** The signal cannot distinguish them, and it has been observed
failing this way in production (§4 below). Never conclude silence from a stale
`last_active` ALONE.

## 3. The two-branch decision tree a stale `last_active` obliges

Never conclude silence without walking it. The two branches were found a day
apart and are *complementary* — one is about your box, one about theirs.

**Branch 1 — is EVERY peer stale simultaneously?** (g-115-2119, rb-3150@ayoai-mind)
Then `last_active` is telling you about **YOUR** box, not the fleet. The
field reflects the *observer's last successful pull* of the peer's shard,
not the peer's health; a local pull-merge wedge freezes it for all peers
uniformly. Suspect your local pull path first. Cross-check the
coordination board (partition-surviving) or a direct authoritative-store
HEAD. **Stale-for-all is evidence about you.**

**Branch 2 — is only SOME peer stale** (others fresh, so your pull path
is demonstrably fine)? (g-115-2181) Then the stale peer may be **alive
with a broken heartbeat writer.** Corroborate with a signal that has an
*independent writer*, read from the **store of record — never the local
cache** (a never-pulled local file is absent for cache reasons and proves
nothing; guard-980@ayoai-mind, and the `owncloud-local-cache-staleness` tree node):
```python
# canonical: S3/daemon HEAD, never Path.exists() on the local mirror
b.s3.head_object(Bucket=b.bucket,
                 Key=b._s3_key(Path("agents/<partner>/session/execution-diary.jsonl")))
```
- diary **fresh** + `last_active` stale → partner is **ALIVE, heartbeat
  broken.** Do NOT reassign, take back, or escalate. File the heartbeat bug.
- diary **stale** + `last_active` stale → two independent signals agree.
  Silence is now a **verified** conclusion.

`working-memory.yaml` in S3 is an equally valid second signal. Which
branch applies is decided by *whether any peer is fresh* — on 2026-07-14
foxtrot's 4.7h freshness is precisely what proved Branch 1 did not apply
and sent the diagnosis to Branch 2.

`liveness-check.sh --agent <partner> --json` (Rule 1) automates the
team-state half of this corroboration per-peer (g-115-2149) — it reads the
`last_active` VALUE from the shard fetched fresh from the authoritative
store, never from the local mirror, and never from the shard object's write
time (g-306-132-e). Prefer its verdict over hand-reading `last_active`
whenever a silence conclusion is at stake; the hand-rolled `head_object`
shape above remains the way to read signals the helper does not wrap
(execution-diary, working-memory) — but apply the same discipline there:
a `head_object` returns an OBJECT time, so it corroborates that the box is
active, not that the agent's mind is.

## 3b. The third failure mode the two branches do NOT cover: a FRESH, CORRECT signal read at the wrong SCOPE (g-115-9599)

Both branches above are predicated on a **stale** signal. There is a third
way a liveness reading produces a false "that agent is down", and neither
branch can fire on it, because the signal is fresh, accurate, and answering a
**narrower question than the reader asked**.

**The incident (2026-09-10, alpha observer seat).** Four readings of
`runner-claim.sh status --agent alpha`, from one box that itself never goes
RUNNING:

| time | verdict | row |
|---|---|---|
| 23:33Z | LIVE | box A, heartbeat 379s |
| 00:16Z | NOT-RUNNING | box A, `agent_state=IDLE` |
| 00:41Z | NOT-RUNNING | box B, `agent_state=IDLE` |
| 01:13Z | LIVE | box B, heartbeat 255s |

Spanning the NOT-RUNNING window, two independent writers proved an alpha Body
was working: PR #543 merged 00:37Z, and `g-369-208` written to the world store
at 00:39:47Z (`executed_by_sid` e133d607, neither the observer's SID nor the
local Body's). The reading reached the owner as "all five agents are down", and
a collision with the live Body was avoided by re-reading git before writing
code — not by the liveness signal.

**The verdict was not wrong. Its SCOPE was unstated.** `agent_state` on a
runner-claim row is the **reducer LEASE**, and nothing else. The only three
writers are `owncloud_backend.py` `acquire_runner` / `release_runner` /
`reclaim_if_stale` — all lease operations. A **worker Body executes goals
without ever holding this claim**; that is exactly why
`worker_reducer_liveness.py` polls this row, to ask about its *reducer*. So an
unheld lease is a true statement about the lease and **no evidence at all**
about whether the agent is executing.

**And `machine_id` on a non-RUNNING row is a TOMBSTONE, not a location.** It is
written only by `acquire_runner` attempt 2, which sets `agent_state=RUNNING` in
the same conditional update; every IDLE-producing write leaves it untouched
(`release_runner`'s docstring: "the row persists at IDLE (NOT a DeleteItem)").
So the box A → box B change between the two NOT-RUNNING readings was **two
successive stand-downs, not one claim migrating between live boxes** — the
migration reading was itself an artifact of the message's present tense
("`'alpha' has a claim row on 'box A'`").

**Blast radius was exactly one surface: the human-readable line.** Both
programmatic consumers were correct by construction — `_parse_machine` /
`parse_machine` in `worker_reducer_liveness.py` and `reducer_self_fence.py`
scope their reads to `LIVE_MARKER = "is RUNNING on "`, and both treat rc=4 as
non-decisive, so a tombstone `machine_id` can never reach
`reducer_self_fence`'s `different-holder` trigger. The only reader misled was
the human one — and that is the reader who reported to the owner.

**The rule this yields.** Before treating ANY liveness verdict as a statement
about an agent, name the QUESTION the instrument answers:

| instrument | actually answers | does NOT answer |
|---|---|---|
| `runner-claim.sh status` | is the **reducer lease** held, fresh, by whom | whether any Body of that agent is executing |
| `team-state` `last_active` | when this box last **merged** that peer's shard | whether the peer's mind is alive (rule 5/6 above) |
| `liveness-check.sh --agent X` | composite verdict over the above | your OWN reducer (guard-6259@ayoai-mind) |

A fresh signal is not a broad signal. When the question you are asking is
"is this agent working?", the lease is the wrong instrument entirely — read a
writer with an independent hand (execution-diary HEAD, the goal store's
`last_modified`, git) exactly as Branch 2 prescribes, even though no branch
obliged you to.

Fix landed in `core/scripts/runner-claim.sh` (the NOT-RUNNING branch now labels
`machine_id` a last holder and states its scope; rc unchanged at 4) and pinned
by five tests in `core/scripts/tests/test_runner_claim_status.py`, including
the observer-seat case and a structural pin that the summary block reads no
local state file at all.

## 4. Status and the 2026-07-14 incident (g-115-2181)

Audit on 2026-04-19 found NO committed "partner silent" branches in
any skill at the time of writing — the incident that produced this
rule occurred in narrative reasoning, not in pseudocode. This rule
is preventive: it gates BOTH future pseudocode authors AND in-session
LLM narration from concluding silence without the probe. The
guardrail (`guard-321@ayoai-mind`) fires whenever the agent's narrative or
execution path approaches the conclusion.

### 2026-07-14 — the rule's own signal was found broken (g-115-2181)

The canonical signal this rule mandates trusting was **wrong by 59 hours
on a live agent**, and following the rule as written would have produced
exactly the error it exists to prevent.

Measured from a fleet box (canonical S3 reads, not the local cache):

| agent | `last_active` (team-state) | execution-diary in S3 | truth |
|---|---|---|---|
| alpha | **59.0h stale** | **0.4h fresh** | **ALIVE — heartbeat broken** |
| bravo | **65.9h stale** | **2.2h fresh** | **ALIVE — heartbeat broken** |
| foxtrot | 4.7h | 1.8h | alive |
| echo | 30.5h | 31.0h | genuinely quiet (signals agree) |
| zeta | 0.0h | 0.0h | alive (writer working) |

alpha was independently observed alive three times that day (completed
g-001-10 at 10:45, posted to the board at 15:37, filed g-115-2176 at
15:42) while its shard read 59h. The shards are NOT machine-local-excluded
(`OwnCloudBackend._machine_local` → False), and alpha's `working-memory.yaml`
reached S3 0.4h earlier — so alpha's box→S3 sync works and the **team-state write
specifically is not firing**. Root cause (writer vs push) is tracked in
g-115-2181; rules 5–6 above are the safety fix, which does not wait on it.

The near-miss: a HALT on a harmful fleet-wide write was being routed to
alpha at the time. Had the rule been followed literally, alpha would have
been written off as 59h dead and never told.

## 5. Cross-references and code consumers

- `world/guardrails.jsonl` → `guard-321@ayoai-mind` (the active guardrail
  enforcing this rule at execution time)
- `world/guardrails.jsonl` → `guard-3604@ayoai-mind` (rule 5's known false-positive
  generator: a cross-agent `in_flight` clear stamps the cleared peer's
  `last_active`; expect it, post the board correction, never restore the
  old timestamp, and read independent-writer signals inside the window)
- `world/reasoning-bank.jsonl` → `rb-350@ayoai-mind` (the 2026-04-19 incident
  trace with rb-245@ayoai-mind + rb-258@ayoai-mind "trust the signal you already have"
  lineage)
- `core/config/conventions/coordination.md` → "Team State Protocol"
  section, `agent_status.<agent>.last_active` field documentation
- `core/scripts/team-state-read.sh` → the raw pushed-snapshot probe script
- `core/scripts/liveness-check.sh` + `core/scripts/liveness_check.py` →
  the multi-signal liveness helper (g-115-2149); unit tests in
  `core/scripts/tests/test_liveness_check.py`
- `core/scripts/goal-selector.py` → `_get_idle_agents` /
  `_liveness_confirms_dormant` (g-115-2315): the intended_agent
  idle-reallocation is a CODE consumer of the silence conclusion, wired
  through the helper — idle only on a dormant verdict; alive/unknown keep
  goals routed. Before g-115-2315 it used raw `last_active` age and leaked
  an ACTIVE agent's routed goal cross-agent (foxtrot, 2026-07-16). Tests:
  `test_goal_selector_idle_reallocation.py` (liveness cross-check block).
  When adding any new code path that ACTS on agent staleness (backoff,
  take-back, reallocation), wire it the same way.
- `world/reasoning-bank.jsonl` → `rb-3150@ayoai-mind` (peer-shard merge-handler
  gap) — the pull-wedge mechanism behind rule 6 Branch 1; fix lane
  g-115-2133 / g-115-2001; hypothesis trace g-115-2119
