"""The daemon's own Server, in a process of its own: the target test_daemon_rss_census.py samples, and the one to
calibrate daemon-rss-census.py against by hand (a live daemon is the wrong place to learn what the instrument can see).

    RUNTIME_DIR=<dir> python _rss_census_server.py <project root>
        [--leak-bytes N [--leak-pair HOOK/EVENT]] [--cold-bytes N]

Server(...).start() is the daemon's: the same routes, the same handler class, the same pid and port files, written to
RUNTIME_DIR (lifecycle.runtime_dir honors it) so the live daemon's state is never touched. What it leaves out is
__main__'s sweep threads. --leak-bytes N makes the served context-reads-record call keep N bytes per call, which is the
positive control: a census that cannot see this cannot see a leak. With --leak-pair the pair's REAL handler runs first
and then keeps the bytes, so the control sits on the branch the production mix drives. --cold-bytes N is the other
control: the FIRST call of each served pair keeps N bytes and no later one does, the shape of an import or a cache built
on first use, which a census that charged it to the load would read as a leak.

The handlers write state under <project root>, so give it a root of its own (the test fixture's, or a copy). For --mix
production that root needs the agent staged as _stage in test_daemon_rss_census.py stages it: the agent's own
local-paths.conf onto the root's world and meta, a bound worker session with its heartbeat carrier, ANOTHER session as
running-session-id, and the --target-file under core/scripts.

The one write that reaches past the root is the liveness tick's: _shared_tick.spawn_detached runs heartbeat-tick.sh from
the repo with the agent in its environment, and that chain ends in the fleet's roster. A rig never spawns it; the call
is logged to <runtime dir>/spawn-calls.jsonl instead, so a test can see that the tick was reached and not run.
"""
import argparse
import json
import mmap
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO), str(REPO / "core" / "scripts")]

import _shared_tick                                       # noqa: E402
from mind_api.src import lifecycle                        # noqa: E402
from mind_api.src.endpoints import hooks_eval as he      # noqa: E402
from mind_api.src.server import Server                    # noqa: E402

KEPT: list = []


def keep(n: int) -> None:
    """Keep n bytes resident, in a private anonymous mapping with every page written. A bytes block of this size can be
    carved out of heap the process already holds and has freed (compiling the modules it imports leaves megabytes of it:
    measured 11 MB more at start with no bytecode cache), and growth that fills freed heap does not move RSS. A fresh
    mapping always does."""
    block = mmap.mmap(-1, n, flags=mmap.MAP_PRIVATE)
    for off in range(0, n, mmap.PAGESIZE):
        block[off] = 1
    KEPT.append(block)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", type=Path)
    ap.add_argument("--leak-bytes", type=int, default=0)
    ap.add_argument("--leak-pair", help="HOOK/EVENT of the pair whose real handler keeps --leak-bytes after it runs")
    ap.add_argument("--cold-bytes", type=int, default=0, help="bytes each served pair keeps on its first call only")
    args = ap.parse_args()
    spawn_log = lifecycle.runtime_dir(args.root) / "spawn-calls.jsonl"

    def no_spawn(script_dir, agent, sid, **kwargs):
        with open(spawn_log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"agent": agent, "sid": sid, "via": kwargs.get("via", "")}) + "\n")
    _shared_tick.spawn_detached = no_spawn
    if args.leak_bytes and args.leak_pair:
        pair = tuple(args.leak_pair.split("/"))
        real = he.HOOKS[pair]

        def leaky_after(ctx, env):
            result = real(ctx, env)
            keep(args.leak_bytes)
            return result
        he.HOOKS[pair] = leaky_after
    elif args.leak_bytes:
        def leaky(ctx, env):
            keep(args.leak_bytes)
            return he.PASS
        he.HOOKS[("context-reads-record", "PostToolUse")] = leaky
    if args.cold_bytes:
        def cold_first(real):
            seen = []

            def wrapped(ctx, env):
                result = real(ctx, env)
                if not seen:
                    seen.append(True)
                    keep(args.cold_bytes)
                return result
            return wrapped
        for pair, real in list(he.HOOKS.items()):
            he.HOOKS[pair] = cold_first(real)
    Server(args.root, 0).start()


if __name__ == "__main__":
    main()
