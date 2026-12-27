#!/usr/bin/env python3
"""agent-file-untrack-undo.py -- a SAFE undo for untracking agent files ().

The g-115-16885 migration's step-4 untrack removes the loop-written agent-store
paths from git and ignores them (a nested agents/.gitignore + `git rm --cached`).
A plain `git revert` of that commit is NOT the undo: it re-adds the paths with the
blobs that existed at untrack time, and git's merge writes over an ignored file by
default (--[no-]overwrite-ignore defaults to `update`; measured git 2.43.0 /
6.8.0-142-generic, g-306-581, iteration-push.sh L1205-1228). Every machine merging
the revert would get untrack-time copies over its LIVE files, and the box holding
the runner claim would then sync those copies into the store.

THIS UNDO makes git track agent files again STARTING FROM THE STORE'S CURRENT
COPIES, with no git step that writes over a live file:

  1. back up   -- record md5 of every live agent file the untrack removed, so a
                   later verification can prove the live bytes never moved.
  2. store first -- pull each agent's stores from the store before the index
                   re-add (owncloud-pull.sh --agent <name> --with-stores; the
                   no-clobber pull SKIPS paths git's index carries, so it must
                   run BEFORE the index re-add). If the pull cannot run, the
                   undo REFUSES rather than re-tracking on untrack-commit blobs
                   (`git show <untrack_commit>:<path>` gives rc 128 for a path
                   the untrack commit removed, so the old stand-in adopted 0
                   files while claiming it adopted all -- g-399-13). A box with
                   no store (a scratch test) passes --source-store as the
                   store's stand-in.
  3. index-only -- `git add -f` the exact paths the untrack commit removed. `git
                   add` stages the WORKTREE bytes into the index and never writes
                   the worktree, so no live file is touched. Because step 2 made
                   the worktree bytes equal the store, the index now tracks the
                   store's current copies.
  4. drop the ignore rules -- remove the nested agents/.gitignore the untrack
                   added, so the paths stop being ignored (otherwise check-ignore
                   still flags them and a later `git add` needs -f).
  5. commit    -- the re-tracking commit. Its blobs are the store's current copies.

A later merge of the re-tracking commit is then a no-op on bytes that already match
where a box re-tracked its own store-current copies, and the existing
_ip_setaside_ignored_overwrites helper (iteration-push.sh) keeps a box's local
bytes aside before a merge replaces them where they could differ.

STORE-FIRST-ON-HOLDER: the store-first step pulls each agent's stores from the
store (owncloud-pull.sh --agent <name> --with-stores; a no-clobber pull that
SKIPS paths git's index carries, so it runs BEFORE the index re-add). The pull
is NOT claim-gated: claim refusal is on store WRITES, not on the pull (the old
docstring said a non-holder cannot pull; that was wrong, g-399-13). This script
takes --source-store <dir> so a scratch test can drive the two-machine shape
without a live store; with no --source-store it pulls the stores, and if the
pull cannot run it REFUSES rather than re-tracking on untrack-commit blobs,
which `git show <untrack_commit>:<path>` cannot give for a path the commit
removed (rc 128).

Usage:
  python3 agent-file-untrack-undo.py --repo <dir> --untrack-commit <sha>
        [--agent <name> ...] [--source-store <dir>] [--ignore-file <path>]
        [--dry-run] [--json]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    """Run a git command in `repo`; return the CompletedProcess."""
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=check,
        encoding="utf-8", errors="surrogateescape",
    )


def _md5(path: Path) -> str | None:
    """md5 of a file's bytes, or None when it cannot be read."""
    try:
        return hashlib.md5(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _untrack_paths(repo: Path, untrack_commit: str) -> list[str]:
    """The agent paths the untrack commit REMOVED from git (its D side).

    Read from the commit's own diff, not from a pathspec list, so the undo re-tracks
    exactly what the untrack removed and nothing else. --no-renames keeps a move
    from hiding as an R (same discipline as _ip_untrack_candidates)."""
    cp = _git(repo, "diff", "--name-only", "--no-renames", "--diff-filter=D",
              f"{untrack_commit}^", untrack_commit, check=False)
    if cp.returncode != 0:
        raise RuntimeError(
            f"cannot read the untrack commit's diff (rc={cp.returncode}): "
            f"{cp.stderr.strip()[:200]}")
    paths = [p for p in cp.stdout.splitlines() if p.strip()]
    # Restrict to agents/ unless the caller names other roots: the untrack of agent
    # files is the migration this undoes.
    return [p for p in paths if p.startswith("agents/")]


def _live_agent_files(repo: Path, paths: list[str]) -> dict[str, str | None]:
    """{rel path: md5 of the LIVE worktree bytes} for every path, before any git op."""
    out: dict[str, str | None] = {}
    for rel in paths:
        full = repo / rel
        out[rel] = _md5(full) if (full.exists() or full.is_symlink()) else None
    return out


def _backup(repo: Path, paths: list[str], backup_dir: Path) -> dict[str, str]:
    """Copy every live agent file into `backup_dir` and return {rel: md5}.

    Archive-before-delete discipline applied as a BACKUP: the store is the
    authoritative copy, but the undo must be able to prove the live bytes never
    moved, and a backup is what it is measured against."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    recorded: dict[str, str] = {}
    for rel in paths:
        full = repo / rel
        if not (full.exists() or full.is_symlink()):
            continue
        dest = backup_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(full, dest)
        md5 = _md5(full)
        if md5 is not None:
            recorded[rel] = md5
    return recorded


def _agents_from_paths(paths: list[str]) -> list[str]:
    """The agent names a path list covers: agents/<name>/... -> <name>."""
    seen: dict[str, None] = {}
    for rel in paths:
        parts = Path(rel).parts
        if len(parts) >= 2 and parts[0] == "agents":
            seen.setdefault(parts[1])
    return sorted(seen)


def _pull_stores(agents: list[str], dry_run: bool) -> tuple[bool, str]:
    """Pull each agent's stores from the store via owncloud-pull.sh.

    The canonical store-first step: owncloud-pull.sh --agent <name> --with-stores
    materialises the loop-written stores (a no-clobber pull that SKIPS paths git's
    index carries, so it must run BEFORE `git add -f` re-adds them). A dry run uses
    --stores-dry-run, which lists and classifies without writing. Returns
    (ok, note). The pull is NOT claim-gated: claim refusal is on store WRITES, not
    on the pull (the old docstring said otherwise and was wrong, g-399-13)."""
    flag = "--stores-dry-run" if dry_run else "--with-stores"
    notes: list[str] = []
    ok = True
    from _runtime_bash import bash_cmd
    for agent in agents:
        cp = subprocess.run(
            bash_cmd("core/scripts/owncloud-pull.sh", "--agent", agent, flag),
            capture_output=True, text=True, check=False,
        )
        out = (cp.stdout or "").strip()
        err = (cp.stderr or "").strip()
        if cp.returncode != 0:
            ok = False
            notes.append(f"agent={agent} rc={cp.returncode}: "
                         f"{(err or out)[:200]}")
        else:
            notes.append(f"agent={agent}: {(out or err)[:200] or 'ok'}")
    return ok, "; ".join(notes)


def _adopt_store(repo: Path, paths: list[str], source_store: Path | None,
                 agents: list[str], dry_run: bool) -> tuple[int, str]:
    """Make the worktree bytes of `paths` equal the store's current copies.

    Returns (adopted_count, note). With `source_store`, copy each path's bytes from
    there (the scratch-test stand-in for the store). Without it, pull the agents'
    stores from the store (owncloud-pull.sh --with-stores, or --stores-dry-run on a
    dry run) and count the paths the pull materialised. If the pull cannot run,
    this REFUSES: the re-tracking must not proceed on untrack-commit blobs, which
    `git show <untrack_commit>:<path>` cannot give for a path the commit removed
    (rc 128) — the old stand-in adopted 0 files while claiming it adopted all
    (g-399-13)."""
    adopted = 0
    note = ""
    if source_store is not None:
        for rel in paths:
            src = source_store / rel
            if not src.exists():
                continue
            if dry_run:
                adopted += 1
                continue
            dest = repo / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
            adopted += 1
        note = (f"adopted {adopted} path(s) from --source-store "
                f"{source_store}")
        return adopted, note
    # No --source-store: pull the stores from the store ().
    if not agents:
        return -1, ("refused: no agent name derivable from the paths, so the "
                    "store pull cannot run; pass --agent or --source-store")
    ok, pull_note = _pull_stores(agents, dry_run)
    if not ok:
        return -1, (f"refused: the store pull failed, so the re-tracking is not "
                    f"run ({pull_note}); run "
                    f"`bash core/scripts/owncloud-pull.sh --agent <name> "
                    f"--with-stores` or pass --source-store")
    if dry_run:
        return adopted, (f"dry-run: store pull would run for "
                         f"{', '.join(agents)} ({pull_note}); adoption is not "
                         f"counted before the pull runs")
    # Real run: the pull materialised the stores; count the untracked paths that
    # now exist on disk (the pull's own per-agent summary is in pull_note).
    for rel in paths:
        if (repo / rel).exists() or (repo / rel).is_symlink():
            adopted += 1
    note = (f"pulled the stores from the store for {', '.join(agents)} "
            f"({pull_note}); {adopted} path(s) present on disk after the pull")
    return adopted, note


def _drop_ignore_rules(repo: Path, ignore_file: Path, dry_run: bool) -> str:
    """Remove the nested agents/.gitignore the untrack added."""
    if not ignore_file.exists():
        return f"no ignore file at {ignore_file}: nothing to drop"
    if dry_run:
        return f"dry-run: would remove {ignore_file}"
    ignore_file.unlink()
    return f"removed {ignore_file}"


def undo(repo: Path, untrack_commit: str, *, agents: list[str] | None = None,
         source_store: Path | None = None, ignore_file: Path | None = None,
         backup_dir: Path | None = None, dry_run: bool = False) -> dict:
    """Run the safe undo. Returns the stats dict (also written with --json)."""
    repo = repo.resolve()
    if not (repo / ".git").exists():
        raise RuntimeError(f"{repo} is not a git repository")

    paths = _untrack_paths(repo, untrack_commit)
    if agents:
        prefixes = tuple(f"agents/{a}/" for a in agents)
        paths = [p for p in paths if p.startswith(prefixes)]
    if not paths:
        return {"error": "the untrack commit removed no agent paths",
                "untrack_commit": untrack_commit}

    stats: dict = {
        "repo": str(repo), "untrack_commit": untrack_commit,
        "paths": len(paths), "dry_run": dry_run,
        "backup_dir": str(backup_dir) if backup_dir else None,
    }

    # 1. back up (before any git op touches a live file)
    if backup_dir is None and not dry_run:
        backup_dir = Path(tempfile.mkdtemp(prefix="agent-untrack-undo-backup-"))
    live_before = _live_agent_files(repo, paths)
    recorded = {} if dry_run else _backup(repo, paths, backup_dir)
    stats["backed_up"] = len(recorded)
    stats["live_before_md5"] = live_before

    # 2. store first (holder operation; --source-store is the scratch-test stand-in)
    agents = _agents_from_paths(paths)
    adopted, note = _adopt_store(repo, paths, source_store, agents, dry_run)
    stats["store_first"] = note
    if adopted < 0:
        stats["error"] = note
        return stats

    # 3. index-only re-add (git add stages worktree bytes; never writes the worktree)
    if dry_run:
        stats["readd"] = f"dry-run: would `git add -f` {len(paths)} path(s)"
    else:
        cp = _git(repo, "add", "-f", "--", *paths, check=False)
        if cp.returncode != 0:
            stats["error"] = (f"git add -f failed (rc={cp.returncode}): "
                              f"{cp.stderr.strip()[:300]}")
            return stats
        stats["readd"] = f"git add -f staged {len(paths)} path(s)"

    # 4. drop the ignore rules
    if ignore_file is None:
        ignore_file = repo / "agents" / ".gitignore"
    stats["ignore"] = _drop_ignore_rules(repo, ignore_file, dry_run)

    # 5. commit
    if dry_run:
        stats["commit"] = "dry-run: would commit the re-tracking"
    else:
        cp = _git(repo, "commit", "-m",
                  f"re-track agent files from the store's current copies "
                  f"(undo of {untrack_commit[:12]})", check=False)
        if cp.returncode != 0:
            stats["error"] = (f"git commit failed (rc={cp.returncode}): "
                              f"{cp.stderr.strip()[:300]}")
            return stats
        stats["commit"] = "committed the re-tracking"

    # verify: the live bytes never moved
    live_after = _live_agent_files(repo, paths)
    moved = [rel for rel in paths if live_before.get(rel) != live_after.get(rel)]
    stats["live_after_md5"] = live_after
    stats["live_moved"] = moved
    stats["live_unchanged"] = len(moved) == 0
    return stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True, help="the checkout to undo in")
    ap.add_argument("--untrack-commit", required=True,
                    help="the sha of the commit that untracked the agent files")
    ap.add_argument("--agent", action="append", default=None,
                    help="restrict to agents/<name>/ (repeatable)")
    ap.add_argument("--source-store", default=None,
                    help="a directory holding the store's current copies "
                         "(scratch-test stand-in for the real store)")
    ap.add_argument("--ignore-file", default=None,
                    help="the nested agents/.gitignore the untrack added")
    ap.add_argument("--backup-dir", default=None,
                    help="where to copy the live agent files before any git op")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true", help="print stats as JSON")
    args = ap.parse_args(argv)

    try:
        stats = undo(
            Path(args.repo), args.untrack_commit,
            agents=args.agent,
            source_store=Path(args.source_store) if args.source_store else None,
            ignore_file=Path(args.ignore_file) if args.ignore_file else None,
            backup_dir=Path(args.backup_dir) if args.backup_dir else None,
            dry_run=args.dry_run,
        )
    except RuntimeError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(stats, indent=2, default=str))
    else:
        print(json.dumps(stats, indent=2, default=str))
    return 0 if stats.get("live_unchanged") and not stats.get("error") else 1


if __name__ == "__main__":
    sys.exit(main())