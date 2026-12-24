#!/usr/bin/env python3
"""git_primary_remote.py — is this box's `origin` the git store the reducer reads?

A worker Body pushes its carrier (refs/workers/<agent>/<sid>) to its own `origin`,
and the reducer consumes carriers from ITS `origin` only (worker-ref-consume.sh).
A box whose `origin` is another store (a mirror whose sync back covers branches but
not carriers) pushes without error and reads its own push back, so it reports the
work delivered while nothing ever consumes it. Measured 2026-12-12: 26 goals closed
completed on commits that never reached the integration branch.

The box cannot see this from its own config (its config IS the mistake), so the
expectation comes from a SHARED source: this deployment's environment registry entry,
core/config/environments/<ENVIRONMENT_ID>.yaml, lists its primary's URL(s) under
`git_primary_remote`. URLs are compared in one spelling (normalize()).

Callers: iteration-push.sh `_ip_push_worker_ref` (every carrier push: worker-loop
Phase 3.8 and the publish at every worker close) and worker_execute.py
git_ref_delivery (check-outputs --verify-delivery).

What is checked is where origin PUSHES: `git remote get-url --push --all`, which is
remote.origin.pushurl when one is set and the fetch URL otherwise. A box whose fetch
URL names the primary but whose pushurl names a mirror delivers nothing; the reverse
delivers fine (reproduced 2026-12-13). With several push URLs, one primary is enough.

CLI exit: 0 origin pushes to a declared primary | 1 origin does NOT | 3 cannot check (no
ENVIRONMENT_ID, no registry entry, nothing declared, or origin unreadable), with the
reason on stdout. A URL is never printed (it can name an account or repository): a
12-character digest of its normalized form stands in for it.
"""
from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

REGISTRY_KEY = "git_primary_remote"


def normalize(url) -> str:
    """One spelling per store: scp-like `[user@]host:path` and
    `ssh://[user@]host[:port]/path` name the same store, and a trailing `/` or
    `.git` changes nothing. Only the host is lowercased."""
    u = str(url or "").strip()
    m = re.match(r"^ssh://(?:[^@/]+@)?([^/:]+)(?::\d+)?(/.*)$", u)
    if not m and "://" not in u:
        m = re.match(r"^(?:[^@/]+@)?([^/:]+):(.*)$", u)
    host, path = (m.group(1).lower(), m.group(2)) if m else ("", u)
    path = path.rstrip("/")
    if path.endswith(".git"):
        path = path[:-4]
    return f"{host}:{path}" if host else path


def digest(url) -> str:
    return hashlib.sha256(normalize(url).encode("utf-8")).hexdigest()[:12]


def declared(environment_id=None, registry_dir=None):
    """(set of normalized primary URLs, "") or (None, why the origin cannot be checked)."""
    if environment_id is None:
        from _paths import ENVIRONMENT_ID as environment_id
    if not environment_id:
        return None, "no ENVIRONMENT_ID on this box"
    from _peer_registry import load_env_registry
    entry = load_env_registry(registry_dir).get(environment_id)
    if entry is None:
        return None, f"no readable registry entry for {environment_id}"
    vals = entry.get(REGISTRY_KEY)
    if isinstance(vals, str):
        vals = [vals]
    urls = {normalize(v) for v in (vals or []) if str(v).strip()}
    if not urls:
        return None, f"{environment_id} declares no {REGISTRY_KEY}"
    return urls, ""


def check(repo, environment_id=None, registry_dir=None):
    """(0, msg) origin is a declared primary; (1, msg) it is not; (3, msg) cannot check."""
    try:
        urls, why = declared(environment_id, registry_dir)
    except Exception as exc:  # reported, never read as "undeclared"
        return 3, f"registry unreadable ({type(exc).__name__}: {exc})"
    if urls is None:
        return 3, why
    try:
        # --push: git pushes to remote.origin.pushurl when one is set, not to the URL it
        # fetches from. --all: every push URL (git pushes to each in turn).
        p = subprocess.run(["git", "-C", str(repo), "remote", "get-url", "--push", "--all", "origin"],
                           capture_output=True, timeout=30)
        out = p.stdout.decode("utf-8")
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        # ValueError: a URL that is not valid UTF-8 (a Windows code page) cannot be
        # decoded; that origin is unreadable (3), not a crash that exits 1. Decoded here,
        # not by text=True: on Windows that error is raised in subprocess's reader thread
        # and stdout comes back None.
        return 3, f"origin unreadable ({type(exc).__name__})"
    pushes = [ln.strip() for ln in out.splitlines() if ln.strip()]
    if p.returncode != 0 or not pushes:
        return 3, "origin unreadable (git remote get-url --push origin failed)"
    hit = next((u for u in pushes if normalize(u) in urls), None)
    if hit is not None:
        return 0, f"origin push URL (digest {digest(hit)}) is a declared primary"
    return 1, (f"origin push URL (digest {', '.join(digest(u) for u in pushes)}) is not a primary this deployment declares "
               f"({REGISTRY_KEY} in its environment registry entry, {len(urls)} declared): "
               f"the reducer reads carriers from the primary only")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=str(_HERE.parents[1]))
    ap.add_argument("--environment-id", default=None, help="test seam; default: this box's ENVIRONMENT_ID")
    ap.add_argument("--registry-dir", default=None, help="test seam; default: core/config/environments")
    a = ap.parse_args(argv)
    rc, msg = check(a.repo, a.environment_id, a.registry_dir)
    print(msg)
    return rc


if __name__ == "__main__":
    sys.exit(main())
