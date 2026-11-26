# Product-Repo Staleness Visibility (g-115-4782)

How an agent that is about to conclude something from a product checkout learns that the checkout
does not match origin, without having to think to ask. Three layers, each with a stated cost.

## The failure this prevents

A local clone is a snapshot. `git status` calls a tree "clean" when it is many commits behind, and a
grep of it can answer "this code does not exist" about code that merged an hour earlier. The answer
is well-formed and silent. Recorded instances span two boxes and five repos, include a false TEST
failure (a cross-repo parity pin reading a stale sibling), and include a delegated search that
inherited a parked checkout.

## The mechanism chosen: three layers, cheapest first

| Layer | Where | Network | Cost | Role |
|---|---|---|---|---|
| Loop reporter | `product-repo-freshness.py --pull` (worker-loop Phase -0.25) | throttled fetch, 120 min per repo | seconds per cycle | keeps on-default checkouts current and lists every off-default one |
| Explicit gate | `product-repo-freshness.py --check-read <path>` | fetches, then judges | one fetch | the actuating check before an absence claim |
| Point-of-use reader | `stale-read-advisory-gate.sh` (PreToolUse Bash, Agent, Task) over `read_state` | none, never | local git reads only | tells the reader at the moment of the search |

The point-of-use reader is the layer this goal added. It evaluates a read-shaped Bash command (or a
subagent prompt) that names a path inside an enumerated product repo, and speaks only when the tree is
a HAZARD (off the integration/default branch, with or without an upstream, or behind origin) or
UNVERIFIED (its origin ref was never fetched, or is older than 24 h, so a 0-behind count is not
evidence). Every advisory carries the age of the ref it compared against, which is what option (a)
lacked: a never-fetched ref reads 0 behind while origin is far ahead. `--check-read` now reports the
same age. The advisory is never a deny, fails open on any error, and repeats at most once per repo per
10 minutes.

## Cost, measured

`read_state` over all 68 enumerated repos on one fleet box took 1.09 s in total, 16 ms per repo, with
no network. The gate's wall time on a hazard hit was about 0.36 s including shell start, and about
0.30 s for a command that names no product repo. The hot path never fetches, because a fetch can
take up to the 25 s timeout and a hook that stalls a search is worse than the staleness it reports.

## Options not taken as the primary mechanism, and why

- **(a) report from existing refs, alone.** Rejected as written: it under-reports exactly when the ref
  is stale. Kept, with the ref age and the UNVERIFIED verdict that repair that.
- **(b) a periodic fetch sweep.** Already delivered by the loop reporter's throttled fetch, so no new
  recurring goal was added.
- **(c) fetch on demand at the point of use.** Rejected for the hook (network and a stalled call on
  every search); available on demand as `--check-read`.

## What the point-of-use reader does not see

A path reached only through a shell variable, a `cd` in an earlier call, or a glob the shell expands;
a command that is not read-shaped; a delegated agent that discovers its repo without being given its
path; a checkout whose ref is fresh but whose origin moved after the last fetch (a local ref cannot see
an unfetched commit, so the advisory states the ref age rather than claiming currency). Read
`git -C <repo> show origin/<branch>:<path>` when a conclusion matters.

## Cross-references

- `product-repo-freshness.py` `read_state`, `check_read`, `_ref_age_hours`
- `_stale_read_predicate.py`, `stale-read-advisory-gate.py`, `core/config/hook-registry.json`
- `tests/test_stale_read_advisory.py`
- guard-1759@ayoai-mind, guard-5217@ayoai-mind (prove which tree you measured)
