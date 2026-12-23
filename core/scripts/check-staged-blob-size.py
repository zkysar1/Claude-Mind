#!/usr/bin/env python3
"""check-staged-blob-size.py: refuse a commit that ADDS a file too large for git.

WHY. GitHub rejects a push that carries a blob of 100 MiB or more, and it checks
every object the push adds, not the newest tree. One oversized file committed
anywhere in main's history therefore blocks the rack-to-GitHub mirror of main
and of every ref that descends from that commit. Deleting or splitting the file
afterwards changes nothing; only a history rewrite with every agent stopped
clears it. Measured 2026-12-18 (g-378-19263): commit e23e119826 added a
130,480,183-byte text listing, GitHub's main stopped at 7dbd78ef06, and nothing
on the commit path had looked at size. Replayed over all history that day:
1 blob of 206,755 is at or over the limit, and it is that one.

WHAT IT REFUSES. A staged added or modified blob whose object is not already in
the tree of HEAD, nor of MERGE_HEAD while a merge is being concluded, when it is
  hard  LIMIT bytes or more (100 MiB, where the push is refused), or
  new   NEW_PATH_LIMIT bytes or more (50 MiB) at a path neither tree holds.
The object exemption carries the design: refusing the rename of a file that is
already in history, or the incoming side of a merge, cannot take the object back
out, and would wedge every box that merges main while one such file is in it.
The new tier leaves a store that grows in place to the hard limit and stops a
new file long before it. Measured 2026-12-19 at HEAD: apart from that listing
and one 85.9 MiB append store, the largest tracked file is 10.2 MiB.

--list-worktree --repo R -- ENTRY... applies the same rule to working-tree files
before they are staged. It prints "bytes<TAB>tier<TAB>path" for each file it
would refuse (a directory ENTRY is walked), and "0<TAB>dir-empty<TAB>ENTRY" for
a directory left with nothing to commit. The commit sweep calls it and leaves
those files out, so one oversize file costs one named file and not the commit:
a refusal here leaves the index staged, and a staged index strands the box
(guard-6555). It always exits 0, and a fault of its own prints nothing.

WHAT IT DOES NOT COVER. A clean "git merge" (git runs no pre-commit hook), where
a union-merged append store can grow past the limit; and history made on a box
that does not run this hook.

EXIT. 0 pass, 1 refused. A fault of its own exits 0 with one line on stderr: a
hook that refuses on its own error wedges every commit (guard-4349).

MIND_MAX_BLOB_BYTES sets the hard limit in bytes. It exists for the tests:
GitHub's limit does not move, so raising it in real use re-creates the incident.
MIND_NEW_BLOB_BYTES sets the new-file limit, for the commit that adds a file
which truly belongs in git at that size.
"""
from __future__ import annotations

import os
import stat
import subprocess
import sys

DEFAULT_LIMIT = 100 * 1024 * 1024  # GitHub's hard limit for one file
NEW_PATH_LIMIT = 50 * 1024 * 1024  # a file at a path that is new to history
NAME = "check-staged-blob-size"


def _git(args, stdin=None):
    p = subprocess.run(["git"] + args, input=stdin, capture_output=True)
    if p.returncode != 0:
        raise RuntimeError("git %s rc=%s %s" % (args[0], p.returncode, p.stderr.decode("utf-8", "replace").strip()[:160]))
    return p.stdout


def staged_blobs():
    """[(path, object id)] for every staged added or modified file."""
    raw = _git(["diff", "--cached", "--raw", "--no-abbrev", "--no-renames", "--diff-filter=AM", "-z"])
    parts = raw.split(b"\0")
    out = []
    i = 0
    while i + 1 < len(parts):
        meta = parts[i].decode("ascii", "replace").split()
        path = parts[i + 1].decode("utf-8", "replace")
        i += 2
        if len(meta) < 5 or meta[1] in ("160000", "120000"):
            continue  # a submodule pointer or a symlink is not a file body
        out.append((path, meta[3]))
    return out


def blob_sizes(ids):
    """{object id: size in bytes} for the ids that are blobs."""
    if not ids:
        return {}
    out = _git(["cat-file", "--batch-check=%(objecttype) %(objectsize) %(objectname)"], ("\n".join(ids) + "\n").encode("ascii"))
    sizes = {}
    for line in out.decode("ascii", "replace").splitlines():
        f = line.split()
        if len(f) == 3 and f[0] == "blob":
            sizes[f[2]] = int(f[1])
    return sizes


def tree_objects(rev):
    """Every object id in the tree of rev. Empty when rev does not resolve."""
    p = subprocess.run(["git", "rev-parse", "-q", "--verify", rev + "^{tree}"], capture_output=True)
    if p.returncode != 0:
        return set()
    ids = set()
    for line in _git(["ls-tree", "-r", rev]).split(b"\n"):
        head = line.split(b"\t", 1)[0].split()
        if len(head) == 3:
            ids.add(head[2].decode("ascii", "replace"))
    return ids


def path_in(rev, path):
    """True when the tree of rev holds path."""
    return subprocess.run(["git", "cat-file", "-e", "%s:%s" % (rev, path)], capture_output=True).returncode == 0


def limits():
    """(hard limit, new-file limit) in bytes."""
    return (int(os.environ.get("MIND_MAX_BLOB_BYTES") or DEFAULT_LIMIT),
            int(os.environ.get("MIND_NEW_BLOB_BYTES") or NEW_PATH_LIMIT))


def judge(candidates, hard, new):
    """[(path, size, tier)] for the candidates that may not be committed: the one rule both modes share.

    candidates is [(path, object id, size)].
    """
    candidates = [c for c in candidates if c[2] >= min(hard, new)]
    if not candidates:
        return []
    known = tree_objects("HEAD") | tree_objects("MERGE_HEAD")
    out = []
    for path, oid, size in candidates:
        if oid in known:
            continue
        if size >= hard:
            out.append((path, size, "hard"))
        elif size >= new and not (path_in("HEAD", path) or path_in("MERGE_HEAD", path)):
            out.append((path, size, "new"))
    return out


def worktree_files(entries, floor):
    """[(path, size)] of the regular files at or over floor under the entries. A directory is walked."""
    out = []

    def look(full):
        try:
            st = os.lstat(full)
        except OSError:
            return
        if stat.S_ISREG(st.st_mode) and st.st_size >= floor:
            out.append((full.replace(os.sep, "/"), st.st_size))

    for entry in entries:
        top = entry.rstrip("/") or entry
        if os.path.islink(top):
            continue
        if os.path.isdir(top):
            for root, dirs, files in os.walk(top):
                dirs[:] = [d for d in dirs if d != ".git"]
                for name in files:
                    look(os.path.join(root, name))
        else:
            look(top)
    return out


def list_worktree(argv):
    """The --list-worktree mode: see the module docstring."""
    lines = []
    try:
        repo, entries = ".", []
        i = 0
        while i < len(argv):
            if argv[i] == "--repo" and i + 1 < len(argv):
                repo = argv[i + 1]
                i += 2
            elif argv[i] == "--":
                entries = argv[i + 1:]
                break
            else:
                raise RuntimeError("unknown argument %r" % argv[i])
        os.chdir(repo)
        hard, new = limits()
        found = worktree_files(entries, min(hard, new))
        candidates = [(path, _git(["hash-object", "--", path]).decode("ascii", "replace").strip(), size)
                      for path, size in found]
        refused = judge(candidates, hard, new)
        gone = set(path for path, _size, _tier in refused)
        lines = ["%d\t%s\t%s" % (size, tier, path) for path, size, tier in refused]
        for entry in entries:
            top = entry.rstrip("/") or entry
            if os.path.islink(top) or not os.path.isdir(top) or not any(p.startswith(top + "/") for p in gone):
                continue
            others = _git(["ls-files", "--others", "--exclude-standard", "-z", "--", top])
            left = [p for p in others.decode("utf-8", "surrogateescape").split("\0") if p and p not in gone]
            if not left:
                lines.append("0\tdir-empty\t%s" % entry)
    except Exception as ex:  # fail open: the gate still stands behind the sweep
        sys.stderr.write("[%s] worktree not listed (%s): nothing left out\n" % (NAME, str(ex)[:200]))
        return 0
    text = "".join(line + "\n" for line in lines if "\n" not in line and line.count("\t") == 2)
    sys.stdout.buffer.write(text.encode("utf-8", "surrogateescape"))
    sys.stdout.buffer.flush()
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--list-worktree"]:
        return list_worktree(argv[1:])
    try:
        hard, new = limits()
        blobs = staged_blobs()
        sizes = blob_sizes(sorted(set(oid for _path, oid in blobs)))
        big = judge([(path, oid, sizes.get(oid, 0)) for path, oid in blobs], hard, new)
    except Exception as ex:  # fail open: see EXIT in the module docstring
        sys.stderr.write("[%s] not checked (%s): commit allowed\n" % (NAME, str(ex)[:200]))
        return 0
    if not big:
        return 0
    mib = 1024.0 * 1024.0
    w = sys.stderr.write
    w("[%s] COMMIT REFUSED: %d staged file(s) too large for git.\n" % (NAME, len(big)))
    for path, size, tier in sorted(big, key=lambda b: -b[1]):
        why = ("at or over the limit of %.1f MiB" % (hard / mib)) if tier == "hard" \
            else ("a NEW file at or over %.1f MiB" % (new / mib))
        w("  %9.1f MiB  %s  (%s)\n" % (size / mib, path, why))
    if any(tier == "hard" for _path, _size, tier in big):
        w("GitHub refuses any push whose history holds a file of %.0f MiB or more, and it checks\n"
          "the history, not the newest tree. Once this is committed, the GitHub copy of main\n"
          "stops updating until the history is rewritten with every agent stopped. Splitting\n"
          "or deleting the file in a later commit does not help.\n" % (hard / mib))
    if any(tier == "new" for _path, _size, tier in big):
        w("A new file of %.0f MiB or more is a dump or a listing, not source and not a store that\n"
          "grew in place: GitHub warns at that size and refuses at twice it. For the commit\n"
          "that adds a file which truly belongs in git, MIND_NEW_BLOB_BYTES=<bytes> raises\n"
          "this one limit.\n" % (new / mib))
    w("Before committing: compress it (the 124 MiB listing of 2026-12-18 is 6.5 MB under\n"
      "zstd), keep only the part you need, or leave it out of git (agents/<agent>/temp/ is\n"
      "git-ignored and synced to the store).\n"
      "To take it out of this commit: git restore --staged -- <path>\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())
