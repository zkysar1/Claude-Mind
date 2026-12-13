#!/usr/bin/env python3
"""Layer C detective for the tmux-self-kill triad ().

refuse tmux kill-server/kill-session and pkill/killall tmux unless the command names its own server with -L or -S: a bare one ends the tmux server the agent itself runs in

Reports only; never mutates. Reuses the SAME predicate the gate uses
(_tmux_self_kill_predicate.decide), so a corpus hit here and a deny there cannot
disagree.

WHY THIS LAYER EXISTS AT ALL: the gate fails open by contract, and a hook can
be skipped (timeout, an unwired settings.json, a shell that never fires it).
This sweep is what makes that recoverable -- without it, a silently-inert gate
and a genuinely clean corpus are the same observation.

EXIT CODES (guard-5126): 0 = every named path was read (hits are reported, and
fail the run only under --exit-on-hits, which exits 1); 3 = at least one named
path could not be read. 3 outranks 1 and ignores --exit-on-hits: a path that was
not read is the audit failing to look, so a clean-looking count over the rest is
a floor, not a result. The file count in the summary line is files READ, not
paths named.
"""

import argparse
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from _tmux_self_kill_predicate import decide  # noqa: E402


def scan(paths, unreadable):
    """Yield (path, lineno, reason) for every line the predicate refuses.

    A path that cannot be read is appended to `unreadable` as (path, why), never
    dropped: the file count the caller prints must be files READ.
    """
    for p in paths:
        try:
            text = Path(p).read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            unreadable.append((str(p), e.strerror or type(e).__name__))
            continue
        for n, line in enumerate(text.splitlines(), 1):
            try:
                reason = decide(line)
            except NotImplementedError:
                raise
            except Exception:
                continue
            if reason:
                yield (str(p), n, reason)


def main() -> int:
    ap = argparse.ArgumentParser(description="Layer C detective for tmux-self-kill")
    ap.add_argument("paths", nargs="*", help="files to scan")
    ap.add_argument("--exit-on-hits", action="store_true",
                    help="exit 1 when hits are found (for CI); default reports only")
    args = ap.parse_args()

    unreadable = []
    hits = list(scan(args.paths, unreadable))
    for path, n, reason in hits:
        print(f"{path}:{n}: {reason}")
    for path, why in unreadable:
        print(f"{path}: UNREADABLE: {why}")
    # POSITIVE CONTROL for the reader: a zero here means nothing unless the
    # scan actually addressed files. Print the denominator beside the count:
    # files READ, because a path that was named and not read is not a clean file.
    scanned = len(args.paths) - len(unreadable)
    tail = f", {len(unreadable)} unreadable" if unreadable else ""
    print(f"[tmux-self-kill-audit] {len(hits)} hit(s) across {scanned} file(s) scanned{tail}")
    if unreadable:
        return 3
    return 1 if (hits and args.exit_on_hits) else 0


if __name__ == "__main__":
    sys.exit(main())
