# Rationale: Observer compact re-prime

Referenced from `core/scripts/postcompact-restore.sh` (the observer branch) and
`core/scripts/postcompact-observer-restore.py`. Why a reader or assistant session gets a bounded
re-prime when it autocompacts, why it is built beside the runner guard and not through it, and
what the cost bound is. Goal g-115-6125.

## Why a session that primes once needs a re-prime

A session primes at its start: the Session Start Protocol reads `core/config/modes/<mode>.md`
and runs `/prime`. Autocompact drops both. The SessionStart(compact) hook then runs
`postcompact-restore.sh`, whose runner guard declines any session that holds neither
`running-session-id` nor a forked per-session working memory, and `exit 0`s. So an assistant
that runs for days across compactions (the report that filed g-115-6125) answers from a context
that no longer holds Self, the mode contract or the CRITICAL core as loaded text, and nothing tells
it so.

## Why the hook, and why beside the guard

The trigger is the SessionStart(compact) hook, not a staleness check in `/respond` Step 0. The
hook fires exactly on a compaction, with no model compliance needed to decide that it should. A
Step 0 check is a model judgement with no signal of its own for "a compaction happened" (the
only reliable one is the hook, guard-117), and `assistant.md` already notes that the skill-dedup
gate refuses re-invocation of `/respond` on later turns.

The guard stays exactly as it was. It exists because a runner restore handed to an observer made
an assistant enter the loop (the 2026-05-10 incident named in the script's own comment). Its
discriminator is the one runner/observer test the framework has (rb-632, guard-517), so the new
path sits at the guard's own decline branch instead of adding a second discriminator: a session
reaches it only by being declined, so the runner and a worker Body cannot. Two tests pin that
(a runner whose binding says `assistant` still gets the runner restore and no banner; a forked
worker likewise), and a sabotage that weakens the guard is killed by the existing body-guard
suite and the new one together.

## Why the mode is read from two places

The session's own `binding.yaml` mode wins when it is `reader` or `assistant`: an observer beside
a live loop is bound that way while `agent-mode` says `autonomous`, and that file is the
runner's. Only when the binding does not say does the agent-wide mode speak, and only while the
agent is IDLE. That second clause is the common case after a stop: the reducer path of `/stop`
sets the agent-wide mode with `session-mode-set.sh` and leaves the session's binding at
`autonomous` (only the worker path rewrites a binding), and graceful stop's D6 deletes
`running-session-id`, so a stopped runner session continues as an assistant and its compactions
land in the observer branch. A session whose effective mode is `autonomous`, empty or unknown
gets nothing: this path never speaks to a session that might be a runner.

## Why the contract is lifted and the read set is fixed (the cost bound)

**The contract** is lifted at run time from the mode file by an allowlist of level-2 headings,
never copied into the script. `assistant.md` opens with a Session-Start Sync step that runs a
fetch-and-merge; replaying that on every compaction is not what a restore is for, so a denylist
would have to remember it and an allowlist cannot forget it. The lift is capped at 6,000 bytes
and clipped on a line boundary. Measured 2026-10-31 (g-115-6125): the real lifts are 2,678
bytes (assistant) and 1,106 bytes (reader), and the whole banners 4,033 and 2,446 bytes in the
fake-repo fixture and 4,063 and 2,473 in a real-hook run.

**The re-prime** is a directive to run three read-only reads, a fixed set that names no new
store access: Self, `reasoning-bank-read.sh --recent`, and `guardrail-manifest.sh --critical-only`.
The first two are what the worker loop's Phase -0.5 already reads; the third is the same
component in a mode inside it (guard-2676), because the manifest's full output is the wrong
shape for a call site that needs only the always-on rules.

Measured 2026-10-31 (alpha, Linux 6.8.0-142-generic, 7,331 guardrails in 578 categories):

| Read | Bytes | Note |
|---|---|---|
| `agents/alpha/self.md` | 52,155 | read whole, as the worker loop does |
| `reasoning-bank-read.sh --recent` | 32,125 | bare `--recent` is the 10 newest records |
| `guardrail-manifest.sh --critical-only` | 26,764 | 20 CRITICAL rules in full, no id index |
| **The three reads** | **111,044** | about 48% of the next row |
| `/prime`'s four main loads | 230,794 | Self + The Program (26,014) + full manifest (120,500) + rb recency |

The full id manifest is left out for two reasons. At 120,500 bytes it is already over prime's own
budget (g-115-6893), and its size follows the corpus, so a re-prime that included it would grow
with every guardrail ever filed. `--critical-only` does not: a test feeds it a 9,000-id corpus and
asserts the payload stays under 1 KB. The Program is left out because Self carries the agent's
purpose and The Program is one `world-cat.sh` call away; the banner names both as on-demand.
`guardrails-read.sh --severity CRITICAL` would have needed no change to the manifest, but it
returns 54,437 bytes for the same 20 rules (twice the rendered form), and calling a lower-level
primitive beside the component is the second-copy shape guard-2676 describes.

**Reader sessions get it too.** Their start-up is the same prime, they lose it the same way, and
the reads are read-only: `rb_read` and `guard_read` in `mind_api/src/world/reasoning_bank.py` are
GET handlers that load, filter and annotate, with no write on the `--recent` or `--severity`
paths. Only the lifted contract differs.

**The cost is paid once per compaction**, and the re-prime lands in a context that compaction has
just emptied, so it does not compete with a full window.

## Why every failure leaves the old silent exit

Observers getting nothing is the known-safe state, so the new path may only improve on it. A
missing script is skipped by a file test in the hook; the script catches every exception and exits
0; and the hook's `|| true` is a third net. The script's stderr is deliberately not suppressed, so
a failure is a line in the hook log and not a silence. A restore that fails silently looks the same
as one that never ran, and the worker-restore gap showed what that costs: 12 of 19 worker
compactions got no restore until a measurement found it (2026-09-23, g-375-04).

## What this does not cover

- **Model compliance.** The contract and binding arrive deterministically; the three reads are a
  directive the model must follow. No transcript measurement of compliance exists yet.
- **An unclean stop.** If a session's `running-session-id` still names it after a crash, the
  runner restore, not this path, decides what that session receives. That path is unchanged.
- **A worker that lost its forked working memory.** It reaches this branch, and on an IDLE box (a
  worker box is IDLE by design) whose agent-wide mode is reader or assistant, or which has no
  `agent-mode` file at all (an absent file reads as `reader`), it would receive an observer banner.
  No worker has been seen in that state; the rule above (binding first, agent-wide only while IDLE)
  has no further discriminator to offer for it.
- **Other harnesses.** The banner prints on the same stdout channel every restore uses; its
  delivery by a harness other than Claude Code was not measured (rb-11496 records one that dropped
  the framework's restore banner).
- **Worker Bodies.** Untouched. A worker's identity half of the light prime runs once per session
  behind a sentinel, so Self is not re-read after a worker compaction; that is a separate gap.

## Cross-references

- g-115-6125 — the goal; g-306-211 — the worker light prime this reuses;
  `worker-cycle-preamble.md` — why that prime exists and what it costs per unit
- guard-2676 — one component, several call sites; guard-117 — the hook is the only reliable
  compaction signal; rb-632, guard-517 — runner versus observer by SID; rb-11496 — measure what the
  consumer prints; g-115-6893 — the manifest budget breach
- `core/config/conventions/compact-recovery.md` — what each restore injects
- `core/scripts/tests/test_postcompact_observer_restore.py`,
  `core/scripts/tests/test_postcompact_restore_body_guard.py`,
  `core/scripts/tests/test_guardrail_manifest.py` — the pins
