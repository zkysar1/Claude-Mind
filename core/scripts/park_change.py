#!/usr/bin/env python3
"""Park an uncommitted change that must not land (): park-change.sh <goal-id> <file>...

WHY. The uncommitted-work gate used to leave a worker with a change it did not own two ways out: commit it, or name it
in an override. On 2026-12-25 a worker committed one as "wip", its carrier took it to main, and the shared goal list
could not be read. This is the third way, and it does not touch any branch.

ORDER (archive before restore): the patch against HEAD is kept in this checkout's git folder, read back and checked
against the working tree; only then are the files checked out from HEAD. The store's code is loaded after that, so a change
that does not even load can be parked, and no unfinished store code writes to the store. Last, the patch goes to
world/audit-reports/<goal>/ through the storage backend and is read back; where that fails, the kept copy stays and is named.
A file whose staged version differs from the file itself gets a second patch, of the staged version, on the same way.
Only tracked files: a new file changes nothing for anybody until it is committed."""
from __future__ import annotations

import hashlib
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
# What this machine's own git settings may change in a patch, set back to what `git apply` reads.
PLAIN = ("--no-ext-diff", "--no-textconv", "--no-color", "--no-renames", "--no-relative", "--diff-filter=a",
         "--src-prefix=a/", "--dst-prefix=b/")
PATCH = PLAIN + ("--binary", "--unified=3")


def git(*args: str, feed: bytes = None) -> bytes:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    # --literal-pathspecs: a name with [, * or ? in it means that one file, never others that fit the pattern.
    done = subprocess.run(["git", "-C", str(ROOT), "--literal-pathspecs", "-c", "apply.whitespace=nowarn", *args], input=feed,
                          capture_output=True, timeout=120, env=env)
    if done.returncode:
        raise SystemExit("park-change: git %s failed, nothing was put back: %s"
                         % (args[0], done.stderr.decode("utf-8", "replace").strip()[:300]))
    return done.stdout


def _named(name: str) -> str:
    """A name counts from the caller's folder when it is there, else from the checkout's root."""
    here = Path.cwd() / name
    return str(here) if here.is_relative_to(ROOT) and os.path.lexists(here) else name


def unfinished() -> str:
    """What is half done in this checkout: a merge, a cherry-pick, a revert, a rebase, or nothing."""
    for mark, what in (("MERGE_HEAD", "merge"), ("CHERRY_PICK_HEAD", "cherry-pick"), ("REVERT_HEAD", "revert"),
                       ("rebase-merge", "rebase"), ("rebase-apply", "rebase")):
        if (ROOT / git("rev-parse", "--git-path", mark).decode("utf-8").strip()).exists():
            return what
    return ""


def main(argv) -> int:
    if len(argv) < 2 or not re.match(r"g-[0-9]+-[0-9]+\Z", argv[0]):
        print("usage: park-change.sh <goal-id> <file>...", file=sys.stderr)
        return 2
    half_done = unfinished()
    if half_done:
        print("park-change: a %s is not finished in this checkout. A file put back to HEAD would lose what it brings, and "
              "its push would undo that on main (g-378-20032). Finish it first (a rebase: worker-own-merge.sh start). Nothing was "
              "put back." % half_done, file=sys.stderr)
        return 1
    goal, files = argv[0], [_named(name) for name in argv[1:]]
    names = [n for n in git("diff", *PLAIN, "--name-only", "-z", "HEAD", "--", *files).decode("utf-8").split("\0") if n]
    if not names:
        print("park-change: no tracked file among these differs from HEAD, nothing to park (a name counts from your folder, "
              "else from %s)" % ROOT, file=sys.stderr)
        return 1
    diff = git("diff", *PATCH, "HEAD", "--", *names)
    box = socket.gethostname().lower()
    base = git("rev-parse", "HEAD").decode().strip()
    # The mark of the content in the name: two parkings in one second keep two files.
    stamp = "parked-%s-%s-" % (box, time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    about = ("Parked by %s on %s for %s: an uncommitted change that was not to land.\nBase commit: %s\nFiles: %s\n"
             "To take it up again: git apply --3way <this file>, on a branch of your own.\n\n"
             % (os.environ.get("MIND_AGENT") or "an unnamed agent", box, goal, base, ", ".join(names)))
    patches = {stamp + hashlib.sha256(diff).hexdigest()[:12] + ".patch": about.encode("utf-8") + diff}
    # The checkout below replaces the staged version too: where it is another one than the file, it needs a patch of its own.
    split = [n for n in git("diff", *PLAIN, "--name-only", "-z", "--", *names).decode("utf-8").split("\0") if n]
    index = lambda: git("diff", "--cached", *PATCH, "HEAD", "--", *split) if split else b""  # noqa: E731
    staged = index()
    if staged:
        patches[stamp + hashlib.sha256(staged).hexdigest()[:12] + "-staged.patch"] = (
            about.replace("Parked by", "The STAGED version, which differed from the file itself. Parked by", 1).encode("utf-8") + staged)
    kept = {name: ROOT / git("rev-parse", "--git-path", name).decode("utf-8").strip() for name in patches}
    for name, patch in patches.items():
        kept[name].write_bytes(patch)
        git("apply", "--check", "-R", *(("--cached",) if name.endswith("-staged.patch") else ()), "-", feed=patch)
    if (any(kept[name].read_bytes() != patch for name, patch in patches.items())
            or git("diff", *PATCH, "HEAD", "--", *names) != diff
            or index() != staged):
        raise SystemExit("park-change: the files changed while they were being saved, nothing was put back. Run it again.")
    git("checkout", "HEAD", "--", *names)
    try:
        from _paths import WORLD_DIR
        from storage_backend import get_backend
        folder = Path(WORLD_DIR) / "audit-reports" / goal
        folder.mkdir(parents=True, exist_ok=True)
        backend = get_backend()
        for name, patch in patches.items():
            backend.write_bytes(folder / name, patch)
            if backend.read_authoritative_bytes(folder / name) != patch:
                raise OSError("it reads back differently")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - whatever stopped the store, the change is kept and the files are back
        print("park-change: the files are back at %s and the change is kept, but only on this box: %s. The world did not "
              "take the patch (%s: %s). Copy it there." % (base[:12], ", ".join(map(str, kept.values())), type(exc).__name__, exc),
              file=sys.stderr)
        return 1
    for path in kept.values():
        path.unlink()
    print("parked %d file(s) in %s and put them back to %s: %s"
          % (len(names), ", ".join(str(folder / name) for name in patches), base[:12], ", ".join(names)))
    from _composite_layout_guard import STORE_CODE
    if any(n in {"core/scripts/" + s for s in STORE_CODE} for n in names):
        print("The store service may still run the changed code: bash core/scripts/mind-api-start.sh --restart")
    print("Tell whoever wrote the change where the patch is.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
