# Rationale: Publishing an Assistant Seat's Commits

Referenced from `core/scripts/iteration-push.sh` (`--publish-assistant`) and
`core/scripts/assistant-carrier-hook.sh` (the Stop hook). Why a box where a person works only
through assistant sessions publishes its commits to a carrier ref when a turn ends (g-115-15868).

## The gap

Every other publishing path needs a loop or a worker Body. A loop's close pushes the shared branch,
a worker loop pushes its carrier ref, and the out-of-loop sync tick pushes only for a box whose loop
it can see (`tick_claim_probe.py --pusher` answers `pusher`). A box used only through assistant
sessions answers `noloop`, so nothing published its commits. Measured 2026-11-24: such a seat sat
several commits ahead of origin, one of them a fix its owner had asked for, until a person noticed.

## Why a carrier ref, not the shared branch

- The shared branch belongs to the loop's push path. On a worker box a push of it would carry
  commits past the reducer (guard-3423), and nothing on an assistant seat runs the push path's gates.
- A push of the shared branch must fast-forward, so it lands only while the box is 0 behind. A box
  that has sat with local commits is usually behind as well, so letting the tick push it from
  `noloop` boxes would publish almost never.
- A carrier ref has one writer, the session. The reducer consumes it with its own verdicts (a
  conflict stops that ref rather than reaching the shared branch), exactly like a worker carrier.
- A carrier push needs no fetch and no merge, so it never moves the person's checkout.

## Why a turn-end hook, not a timer or a detector alone

- The hook ships with the repo and runs wherever the assistant session runs, a laptop included. A
  timer must be installed on every box; the sync tick runs from a crontab line the server boxes carry.
- A detector reports and delivers nothing. The clone census already reports drift on server boxes.
- The Stop hook that keeps the loop alive (`stop-hook.sh`) is a separate hook slot, so this one
  can never change whether a turn may end, and its network call never spends that hook's budget.

## The gates

All in `--publish-assistant`, in cost order: the checkout is on main; no merge, cherry-pick, revert
or rebase is in progress; this HEAD was not published before (a marker file inside `.git/`); at
least one non-merge commit is on no origin remote-tracking ref and was not published before; the
batch is smaller than `ITERATION_PUSH_BULK_ALARM` (a bulk push is never silent, guard-1145, so a
larger batch is surfaced once per HEAD with the command to publish it by hand); the probe answers
`noloop`, and every other answer publishes nothing. The hook adds one gate of its own: the
session's mode is `assistant` (a loop's commits have their own path, and a reader session writes
nothing). That mode is the session's own, asked of `session-mode-get.sh`: a session its worker
`/stop` landed answers with its binding's mode, and every other session with the agent-wide
`agent-mode` file. The file belongs to the box and a worker stop never writes it, so read alone it
left a landed assistant session unpublished wherever it still said `autonomous` (g-378-18674). The
hook always exits 0 and never returns a block (guard-141).

## What it does not cover

- A commit made outside any turn, by hand after the last turn ended, waits for the next turn end.
- A session with no agent binding has no ref name, so nothing is published. The hook then calls
  `iteration-push.sh --publish-assistant` with an empty agent, which prints `ASSISTANT-PUBLISH-UNBOUND n=N`
  once per HEAD when N commits are at stake on a box with no loop, and the hook relays it as one message
  naming the push to run by hand (g-378-19258). A box where a loop runs, and a box with nothing unpushed,
  stay silent. The stale-binding sweep, which took such a binding from a resumed idle session, no longer
  sweeps the session whose hook called it.
- An amend or rebase of already published commits makes the next push from the same session
  non-fast-forward: git refuses it, the hook surfaces the failure, and nothing is forced.
- A harness that runs no Stop hooks.
- A box whose agent-state is a stale RUNNING reads as `pusher` until the session-start recovery
  gate clears it.

## Cross-references

- guard-3423, guard-1145, guard-141
- `core/scripts/tick_claim_probe.py` (`--pusher`)
- `core/scripts/worker-ref-consume.sh` (the consumer of carrier refs)
- `core/scripts/tests/test_assistant_carrier_publish.py`
