#!/usr/bin/env python3
"""Old commit id -> the id it became, from this clone's own record of a history purge.

WHY. When a remote purges a path from history (git-history-purge.sh), every commit that
descends from the commit that added it gets a new id. A sha a goal or a note cited BEFORE
the purge is an OLD id: no ref names it any more, so a lookup that asks "does a remote
branch contain this sha?" answers no for work that shipped. This module holds the two
answers such a lookup needs, one for each window the purge opens.

AFTER THIS CLONE MIGRATED. history-purge-check.sh keeps this clone's old and new ids in
<git common dir>/history-purged/<commit>.map, one "<old> <new>" line each, written when it
moves over, from the ids the server wrote. There is no id map in the repository and none to
keep: every clone writes its own, once. twin_map() reads them; twin_of() turns a cited id (a
whole sha, or the 7+ character prefix a note quotes) into the id it became.

BETWEEN THE REMOTE'S PURGE AND THIS CLONE'S MIGRATION. The remote ref no longer holds the old
line and this clone's own refs still do, so "is this sha on the remote?" is no for everything
on the old line. purge_pending() asks history-purge-check.sh --dry-run, the one place that
knows what a migration would do, and returns what it said. While it says anything, a lookup
against that ref has no answer for an id that descends from the purge, and must say so.

Both fail open: a map that cannot be read is no twin, and a check that cannot run is nothing
pending, so a half-installed tree behaves as it did before a purge existed. Nothing here
writes. Callers: commit-reachability.py (triage) and completed-not-committed-sweep.py.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from _runtime_bash import bash_cmd  # never a bare "bash" argv: win32 resolves it to the WSL stub (guard-580)

_FULL = re.compile(r"[0-9a-f]{40}")
_CITED = re.compile(r"[0-9a-f]{7,40}")
# A later purge rewrites the first one's twins, so a cited id can need more than one hop.
_MAX_HOPS = 8


def _common_dir(repo):
    """The git common dir of `repo` (the one every linked worktree shares), or None."""
    try:
        p = subprocess.run(["git", "-C", str(repo), "rev-parse", "--git-common-dir"],
                           capture_output=True, text=True, timeout=30)
    except Exception:
        return None
    if p.returncode != 0 or not p.stdout.strip():
        return None
    d = Path(p.stdout.strip())
    return d if d.is_absolute() else Path(str(repo)) / d


def twin_map(repo):
    """{old id: new id} from every <git common dir>/history-purged/*.map; {} when there is none."""
    twins = {}
    d = _common_dir(repo)
    if d is None:
        return twins
    try:
        files = sorted((d / "history-purged").glob("*.map"))
    except OSError:
        return twins
    for f in files:
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            parts = line.split()
            if len(parts) >= 2 and _FULL.fullmatch(parts[0]) and _FULL.fullmatch(parts[1]):
                twins[parts[0]] = parts[1]
    return twins


def twin_of(twins, cited):
    """The id `cited` became, or None when `twins` has none for it.

    `cited` is a whole sha or a prefix of 7+ hex characters, the way a goal's note quotes it.
    A prefix that fits two different old ids names neither. An id that maps to itself has no
    twin: it was not rewritten.
    """
    if not twins or not isinstance(cited, str):
        return None
    cur = cited.strip().lower()
    if not _CITED.fullmatch(cur):
        return None
    start, out, hops = cur, None, set()
    for _ in range(_MAX_HOPS):
        if len(cur) == 40:
            nxt = twins.get(cur)
        else:
            fits = {v for k, v in twins.items() if k.startswith(cur)}
            nxt = next(iter(fits)) if len(fits) == 1 else None
        if nxt is None or nxt in hops:
            break
        hops.add(nxt)
        out, cur = nxt, nxt
    if out is None or out == start:
        return None
    return out


def purge_pending(repo, ref="origin/main", script=None, timeout=60):
    """What history-purge-check.sh --dry-run says a migration of this clone would do.

    One line per purge the remote made that this clone has not followed yet; [] when there
    is none, and [] when the check cannot run (fail open).
    """
    script = script or os.path.join(os.path.dirname(os.path.abspath(__file__)), "history-purge-check.sh")
    if not os.path.isfile(script):
        return []
    try:
        p = subprocess.run(bash_cmd(script, "--repo", Path(str(repo)).as_posix(), "--ref", ref, "--dry-run"),
                           capture_output=True, text=True, timeout=timeout)
    except Exception:
        return []
    if p.returncode != 0:
        return []
    return [ln.strip() for ln in p.stdout.splitlines() if ln.startswith("history-purge: dry-run:")]

