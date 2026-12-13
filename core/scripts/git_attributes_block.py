#!/usr/bin/env python3
"""Write the release's git attribute routes into this clone's .git/info/attributes ().

A deployment keeps its own root .gitattributes and an install never overwrites it, so a route the
release adds later never reaches that file. The routes travel in core/config/git-attributes-release.txt
instead, and this writes them, plus the readings routes of a world kept inside the repository, into a
marked block of .git/info/attributes. That file is per-clone git state, like the merge-driver
registration in install-git-hooks.sh, which calls this at every session start; git ranks it above the
root .gitattributes, so a route in the block is the one that holds. Only the marked block is ever
rewritten: lines outside it are kept as they are.

A world kept inside the repository tracks its readings ledgers (a world outside it does not, so there
is nothing to route). Two boxes appending to a tracked ledger would conflict at merge. The driver
behind merge=ayoai-ledger dispatches by basename: the dated-entry ledgers and the intake reading have
handlers, and any other append-only .jsonl (the burn meter) is line-unioned, so one route covers them.

Idempotent (writes only on change) and fail-open: the CLI always exits 0 and says what it did on stderr.
"""
import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

BEGIN = ("# >>> release attribute routes: managed by core/scripts/install-git-hooks.sh, "
         "edit core/config/git-attributes-release.txt instead >>>")
END = "# <<< release attribute routes <<<"
ROUTES_FILE = Path("core") / "config" / "git-attributes-release.txt"
# A path git would read as pattern syntax, or that a line could not carry: left unrouted, loudly.
_UNSAFE_PATH = re.compile(r"[\s*?\[\]\\!#]")


def release_lines(root):
    """The routes of the release file: its non-blank, non-comment lines, in order."""
    text = (Path(root) / ROUTES_FILE).read_text(encoding="utf-8")
    return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]


def world_lines(root, world):
    """The readings route for a world kept inside the repository, [] for one outside it."""
    try:
        rel = Path(world).resolve().relative_to(Path(root).resolve()).as_posix()
    except (ValueError, OSError):
        return []
    if rel in ("", ".") or _UNSAFE_PATH.search(rel):
        return []
    return [f"{rel}/readings/* merge=ayoai-ledger"]


def render_block(lines):
    return "\n".join([BEGIN, *lines, END]) + "\n"


def merge_block(existing, block):
    """`existing` with the managed block replaced by `block`, or appended when there is none.

    None when a BEGIN marker has no END after it: a truncated or hand-edited region is left alone
    rather than guessed at.
    """
    lines = existing.splitlines()
    if BEGIN not in lines:
        base = existing if (not existing or existing.endswith("\n")) else existing + "\n"
        return base + ("\n" if base.strip() else "") + block
    start = lines.index(BEGIN)
    if END not in lines[start + 1:]:
        return None
    stop = lines.index(END, start + 1)
    return "\n".join(lines[:start] + block.rstrip("\n").splitlines() + lines[stop + 1:]) + "\n"


def info_attributes_path(root):
    """The clone's info/attributes, in the common git dir (a linked worktree shares it)."""
    r = subprocess.run(["git", "-C", str(root), "rev-parse", "--git-path", "info/attributes"],
                       capture_output=True, text=True, timeout=20)
    if r.returncode != 0 or not r.stdout.strip():
        return None
    path = Path(r.stdout.strip())
    return path if path.is_absolute() else Path(root) / path


def install(root, world=None, info_path=None, dry_run=False):
    """Write the managed block (not when dry_run). Returns a one-line status; never raises on an unreadable input."""
    root = Path(root)
    try:
        lines = release_lines(root)
    except OSError as e:
        return f"skipped: cannot read {ROUTES_FILE.as_posix()} ({type(e).__name__})"
    if not lines:
        return f"skipped: {ROUTES_FILE.as_posix()} holds no routes"
    extra = world_lines(root, world) if world else []
    target = Path(info_path) if info_path else info_attributes_path(root)
    if target is None:
        return "skipped: no git dir"
    existing = target.read_text(encoding="utf-8") if target.is_file() else ""
    merged = merge_block(existing, render_block(lines + extra))
    if merged is None:
        return f"skipped: {target} has a '{BEGIN[:24]}...' marker with no end marker; fix it by hand"
    if merged == existing:
        return f"unchanged ({len(lines)} release route(s), {len(extra)} world route(s))"
    if dry_run:
        return f"would update ({len(lines)} release route(s), {len(extra)} world route(s))"
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".attributes-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(merged)
        os.replace(tmp, target)
    except OSError as e:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return f"skipped: could not write {target} ({type(e).__name__})"
    return f"updated ({len(lines)} release route(s), {len(extra)} world route(s))"


def default_world():
    try:
        import _paths
        return _paths.WORLD_DIR
    except Exception:  # the world is optional here: a clone with none just gets the release routes
        return None


def main(argv=None):
    ap = argparse.ArgumentParser(description="Write the release's git attribute routes into .git/info/attributes.")
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[2]))
    ap.add_argument("--world", default=None, help="the world dir (default: the one _paths resolves)")
    ap.add_argument("--info-attributes", default=None, help="write here instead of the clone's own file")
    args = ap.parse_args(argv)
    world = args.world if args.world is not None else default_world()
    print("[git-attributes-block] " + install(args.root, world, args.info_attributes), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
