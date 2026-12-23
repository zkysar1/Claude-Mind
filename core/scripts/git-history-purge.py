#!/usr/bin/env python3
"""git-history-purge.py: take one path out of every commit that descends from one bad commit.

WHY. A hosted mirror can refuse a push whose history holds an oversized blob, and
it checks every object the push adds, not the newest tree. Once such a commit is
on the main line, every ref that descends from it is refused for good, and
deleting the file in a later commit changes nothing. The object has to leave the
history of every ref that holds it.

WHY NOT A GENERAL HISTORY FILTER. A general filter re-creates every commit it
walks, and a re-created signed commit loses its signature, so its id changes and
so does the id of everything after it. Measured 2026-12-19 on a copy of a live
repository (80,507 commits, 417 of them signed): a one-path filter changed 80,482
commit ids, everything after the first signed commit, where only the descendants
of one commit needed to change. That turns one fast-forward into a forced push
of the whole history and a re-clone of every checkout.

WHAT THIS DOES. It writes a TWIN of each commit that is BAD or has BAD as an
ancestor: the same bytes, except that the tree no longer holds PATH and each
parent line names the parent's twin. Every other commit keeps its id, signed or
not. Then it points every ref that held BAD at the twin of its tip, in one
transaction that fails whole if any ref moved meanwhile.

THE TWIN OF A COMMIT DEPENDS ONLY ON THE COMMIT. So the same run on a server and
on each clone writes the same ids, in any order and with no id map carried
between them. A clone keeps its unpushed commits (their twins descend from the
server's new tip, so the next push is a fast-forward) and its uncommitted work.
A clone that already merged the new line into the old one gets that merge folded
back: a merge whose parents turn out to be one line is replaced by that line.

IN A CHECKOUT (--apply), for each worktree whose HEAD held BAD: the removal of
PATH is staged and the file deleted FIRST, while HEAD still names the old
commit, and the refs move second. A commit made in between then carries the
removal and descends from BAD, so the ref transaction fails (exit 4) and the
next run twins that commit too. The other order would let a sweep re-add the
file as a new one.

WHAT IT REFUSES (exit 3, nothing changed): a merge, rebase, cherry-pick, revert
or bisect in progress, an index.lock, a shallow clone. What it leaves alone and
reports: refs/stash (its older entries live only in a reflog), annotated tags,
symbolic refs.

SELF-CHECK before any ref moves (exit 5, nothing changed): every new tip is
connected, BAD is an ancestor of none of them, and no removed object is still
reachable from them under another name.

A CLONE COPIES A PURGE, IT NEVER STARTS ONE (--require-twin-on REF, exit 6,
nothing changed). The twin of BAD is one exact commit, fixed by BAD and the
paths. A clone names the ref it follows; unless that ref already holds the
twin, the remote has not made this purge of these paths and the clone must
not make it either: its history would leave the remote's for good. A list of
purges in a tracked file is a hint anyone can write. This is the proof.

Without --apply it only plans: it writes the twins (unreferenced objects, which
the next gc removes) and prints what it would move. It changes no ref, index or
file.

EXIT. 0 done, or nothing to do; 2 usage; 3 unsafe state; 4 a ref moved while it
worked (run it again); 5 self-check failed; 6 the ref named by --require-twin-on
does not hold the twin of BAD.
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
import time
import zlib

NAME = "git-history-purge"
EXIT_OK, EXIT_USAGE, EXIT_UNSAFE, EXIT_MOVED, EXIT_CHECK, EXIT_UNPROVEN = 0, 2, 3, 4, 5, 6
_REDIRECTS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_COMMON_DIR",
              "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES")
SIG_HEADERS = (b"gpgsig", b"gpgsig-sha256")
IN_PROGRESS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG", "rebase-merge", "rebase-apply",
               "index.lock")
DEFAULT_SKIP = ("refs/stash",)
TREE_MODE = b"40000"


class Fail(Exception):
    def __init__(self, code: int, msg: str):
        super().__init__(msg)
        self.code = code


def say(msg: str) -> None:
    print("[%s] %s" % (NAME, msg), file=sys.stderr)


class Repo:
    """One repository: git calls, one object reader, and a writer of loose objects."""

    def __init__(self, path: str):
        self.path = os.path.abspath(path)
        self.env = {k: v for k, v in os.environ.items() if k not in _REDIRECTS}
        self.env["GIT_NO_REPLACE_OBJECTS"] = "1"   # read what is stored, not what a replace ref says
        self._reader = None
        self._prober = None
        self._known: set = set()
        self.wrote = 0
        if self.git("rev-parse", "--git-dir", ok=(0, 128)).returncode != 0:
            raise Fail(EXIT_USAGE, "%s is not a git repository" % self.path)
        self.objects = os.path.abspath(os.path.join(self.path, self.text("rev-parse", "--git-path", "objects")))
        if self.text("rev-parse", "--show-object-format", ok=(0, 128, 129)) not in ("sha1", ""):
            raise Fail(EXIT_USAGE, "only sha1 repositories are handled")

    def git(self, *args, cwd=None, stdin=None, ok=(0,)):
        p = subprocess.run(["git", "-C", cwd or self.path, *args], input=stdin, capture_output=True, env=self.env)
        if p.returncode not in ok:
            raise Fail(EXIT_UNSAFE, "git %s: rc %d: %s" % (" ".join(args[:3]), p.returncode,
                                                         p.stderr.decode("utf-8", "replace").strip()[:500]))
        return p

    def text(self, *args, **kw) -> str:
        return self.git(*args, **kw).stdout.decode("utf-8", "surrogateescape").strip()

    def _pipe(self, flag: str):
        return subprocess.Popen(["git", "-C", self.path, "cat-file", flag], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, env=self.env)

    def read(self, sha: str):
        """(type, bytes) of a stored object."""
        if self._reader is None:
            self._reader = self._pipe("--batch")
        r = self._reader
        r.stdin.write(sha.encode("ascii") + b"\n")
        r.stdin.flush()
        head = r.stdout.readline().split()
        if len(head) != 3:
            raise Fail(EXIT_CHECK, "object %s is not in this repository" % sha)
        size = int(head[2])
        data = r.stdout.read(size)
        if len(data) != size:
            raise Fail(EXIT_CHECK, "short read of object %s" % sha)
        r.stdout.read(1)
        return head[1].decode("ascii"), data

    def has(self, sha: str) -> bool:
        if self._prober is None:
            self._prober = self._pipe("--batch-check")
        p = self._prober
        p.stdin.write(sha.encode("ascii") + b"\n")
        p.stdin.flush()
        return not p.stdout.readline().rstrip().endswith(b"missing")

    def write(self, kind: str, data: bytes) -> str:
        """Store one object and return its id. An object that is already there is left as it is."""
        head = b"%s %d\x00" % (kind.encode("ascii"), len(data))
        sha = hashlib.sha1(head + data).hexdigest()
        if sha in self._known:
            return sha
        if not self.has(sha):
            d = os.path.join(self.objects, sha[:2])
            os.makedirs(d, exist_ok=True)
            final = os.path.join(d, sha[2:])
            fd, tmp = tempfile.mkstemp(prefix="tmp_obj_", dir=d)
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(zlib.compress(head + data))
                    fh.flush()
                    os.fsync(fh.fileno())
                os.chmod(tmp, 0o444)
                if os.path.exists(final):
                    os.chmod(tmp, 0o644)
                    os.unlink(tmp)
                else:
                    os.replace(tmp, final)
                    self.wrote += 1
            except BaseException:
                try:
                    os.chmod(tmp, 0o644)
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        self._known.add(sha)
        return sha

    def close(self) -> None:
        for p in (self._reader, self._prober):
            if p is not None:
                try:
                    p.stdin.close()
                    p.wait(timeout=10)
                except Exception:
                    p.kill()


def parse_tree(data: bytes):
    """[(mode, name, raw 20-byte id)] in stored order."""
    out, i, n = [], 0, len(data)
    while i < n:
        sp = data.index(b" ", i)
        nul = data.index(b"\x00", sp)
        out.append((data[i:sp], data[sp + 1:nul], data[nul + 1:nul + 21]))
        i = nul + 21
    return out


def build_tree(entries) -> bytes:
    return b"".join(m + b" " + n + b"\x00" + s for m, n, s in entries)


def split_commit(raw: bytes):
    """(tree, [parents], other header lines, separator, body). The header ends at the first empty line."""
    head, sep, body = raw.partition(b"\n\n")
    lines = head.split(b"\n")
    if not lines[0].startswith(b"tree "):
        raise Fail(EXIT_CHECK, "a commit does not start with its tree line")
    i, parents = 1, []
    while i < len(lines) and lines[i].startswith(b"parent "):
        parents.append(lines[i][7:].decode("ascii"))
        i += 1
    return lines[0][5:].decode("ascii"), parents, lines[i:], sep, body


def join_commit(tree: str, parents, rest, sep: bytes, body: bytes) -> bytes:
    """The commit again with a new tree and parents. A signature is dropped: it signed the old bytes."""
    lines = [b"tree " + tree.encode("ascii")] + [b"parent " + p.encode("ascii") for p in parents]
    dropping = False
    for ln in rest:
        if dropping and ln.startswith(b" "):
            continue
        dropping = ln.split(b" ", 1)[0] in SIG_HEADERS
        if not dropping:
            lines.append(ln)
    return b"\n".join(lines) + sep + body


def make_trie(paths) -> dict:
    trie: dict = {}
    for p in paths:
        parts = [x for x in p.replace("\\", "/").split("/")]
        if not p or p.startswith("/") or any(x in ("", ".", "..") for x in parts):
            raise Fail(EXIT_USAGE, "--path must be a plain path inside the repository: %r" % p)
        node = trie
        for x in parts[:-1]:
            nxt = node.get(x.encode("utf-8"))
            if nxt is None and x.encode("utf-8") in node:
                break                       # a shorter path already removes this whole directory
            if nxt is None:
                nxt = node[x.encode("utf-8")] = {}
            node = nxt
        else:
            node[parts[-1].encode("utf-8")] = None
    return trie


class Purger:
    """Trees without the named paths. removed maps each object taken out to the path it sat at."""

    def __init__(self, repo: Repo, paths):
        self.repo, self.trie = repo, make_trie(paths)
        self.memo: dict = {}
        self.removed: dict = {}

    def _tree(self, sha: str, node: dict, prefix: bytes):
        key = (sha, id(node))
        if key in self.memo:
            return self.memo[key]
        kind, data = self.repo.read(sha)
        if kind != "tree":
            raise Fail(EXIT_CHECK, "%s is a %s where a tree was expected" % (sha, kind))
        out, changed = [], False
        for mode, name, raw in parse_tree(data):
            if name in node:
                sub = node[name]
                if sub is None:
                    changed = True
                    self.removed.setdefault(raw.hex(), (prefix + name).decode("utf-8", "replace"))
                    continue
                if mode == TREE_MODE:
                    new = self._tree(raw.hex(), sub, prefix + name + b"/")
                    if new != raw.hex():
                        changed = True
                        if new is not None:             # an emptied directory leaves the tree, as git stores none
                            out.append((mode, name, bytes.fromhex(new)))
                        continue
            out.append((mode, name, raw))
        res = sha if not changed else (self.repo.write("tree", build_tree(out)) if out else None)
        self.memo[key] = res
        return res

    def root(self, sha: str) -> str:
        res = self._tree(sha, self.trie, b"")
        return self.repo.write("tree", b"") if res is None else res


def worktrees(repo: Repo):
    """[{path, head, branch|None, gitdir}] for every checked-out worktree that still exists."""
    out, cur = [], {}
    for line in repo.text("worktree", "list", "--porcelain").split("\n") + [""]:
        if not line:
            if cur.get("path") and not cur.get("bare") and os.path.isdir(cur["path"]) and cur.get("head"):
                cur["gitdir"] = repo.text("rev-parse", "--absolute-git-dir", cwd=cur["path"])
                out.append(cur)
            cur = {}
        elif line.startswith("worktree "):
            cur["path"] = line[9:]
        elif line.startswith("HEAD "):
            cur["head"] = line[5:]
        elif line.startswith("branch "):
            cur["branch"] = line[7:]
        elif line == "bare":
            cur["bare"] = True
    return out


def in_progress(wt: dict):
    return [n for n in IN_PROGRESS if os.path.exists(os.path.join(wt["gitdir"], n))]


def is_ancestor(repo: Repo, a: str, b: str) -> bool:
    return repo.git("merge-base", "--is-ancestor", a, b, ok=(0, 1)).returncode == 0


def plan(repo: Repo, bad_rev: str, paths, skip, log=say, proof_ref=None) -> dict:
    """Write the twins and return what --apply would move. Changes no ref, index or file."""
    t0 = time.time()
    res = {"bad": None, "paths": list(paths), "refs": [], "detached": [], "fix_worktrees": [], "unsafe": [],
           "skipped": {"refs": [], "tags": [], "symrefs": []}, "commits_walked": 0, "commits_rewritten": 0,
           "merges_folded": 0, "removed": {}, "map": {}, "note": ""}
    bad = repo.text("rev-parse", "--verify", "--quiet", bad_rev + "^{commit}", ok=(0, 1, 128))
    if not bad:
        res["note"] = "the bad commit is not in this repository: nothing to do"
        return res
    res["bad"] = bad
    if repo.text("rev-parse", "--is-shallow-repository", ok=(0, 128, 129)) == "true":
        raise Fail(EXIT_UNSAFE, "this is a shallow clone: its history is cut, so a twin cannot be trusted")

    purger = Purger(repo, paths)
    bad_tree, bad_parents, bad_rest, bad_sep, bad_body = split_commit(repo.read(bad)[1])
    bad_new_tree = purger.root(bad_tree)
    if bad_new_tree == bad_tree:
        raise Fail(EXIT_USAGE, "none of the paths is in the tree of %s: nothing to purge" % bad[:12])
    for p in bad_parents:
        ptree = split_commit(repo.read(p)[1])[0]
        if purger.root(ptree) != ptree:
            raise Fail(EXIT_USAGE, "a path is already in %s, a parent of the commit named: name the commit "
                                   "that ADDED it" % p[:12])
    twin = {bad: repo.write("commit", join_commit(bad_new_tree, bad_parents, bad_rest, bad_sep, bad_body))}
    tree_of = {twin[bad]: bad_new_tree}
    bad_twin = twin[bad]
    if proof_ref:
        tip = repo.text("rev-parse", "--verify", "--quiet", proof_ref + "^{commit}", ok=(0, 1, 128))
        if not tip:
            raise Fail(EXIT_UNPROVEN, "%s is not a commit here, so it cannot show that this purge was made: "
                                      "nothing changed" % proof_ref)
        if not is_ancestor(repo, bad_twin, tip):
            raise Fail(EXIT_UNPROVEN, "%s does not hold %s, the twin of %s without these paths: the history it "
                                      "follows has not had this purge, so nothing changed"
                       % (proof_ref, bad_twin[:12], bad[:12]))

    # refs and worktree HEADs that hold BAD
    fmt = "%(objectname)%00%(objecttype)%00%(refname)%00%(symref)"
    targets = []
    for line in repo.git("for-each-ref", "--contains", bad, "--format=" + fmt).stdout.decode(
            "utf-8", "surrogateescape").split("\n"):
        if not line:
            continue
        sha, kind, ref, symref = line.split("\x00")
        if symref:
            res["skipped"]["symrefs"].append(ref)
        elif kind != "commit":
            res["skipped"]["tags"].append(ref)
        elif any(ref == s or ref.startswith(s.rstrip("/") + "/") for s in skip):
            res["skipped"]["refs"].append(ref)
        else:
            targets.append((ref, sha))
    wts = worktrees(repo)
    held = []
    for wt in wts:
        if is_ancestor(repo, bad, wt["head"]):
            held.append(wt)
            busy = in_progress(wt)
            if busy:
                res["unsafe"].append("%s: %s" % (wt["path"], ", ".join(busy)))
    tips = sorted({sha for _, sha in targets} | {wt["head"] for wt in held})
    if not tips:
        res["note"] = "no ref or worktree holds the bad commit: nothing to do"
        return res

    # every commit between BAD's parents and the tips, parents first
    feed = "\n".join(tips + ["^" + p for p in bad_parents]) + "\n"
    walk = repo.git("rev-list", "--topo-order", "--reverse", "--parents", "--stdin",
                    stdin=feed.encode("ascii")).stdout.decode("ascii").split("\n")
    has_old, has_new = {bad}, {bad_twin}
    for line in walk:
        if not line:
            continue
        c, *ps = line.split(" ")
        res["commits_walked"] += 1
        if any(p in has_new for p in ps):
            has_new.add(c)
        if c == bad:
            continue
        if not any(p in has_old for p in ps):
            continue
        has_old.add(c)
        tree, parents, rest, sep, body = split_commit(repo.read(c)[1])
        new_tree = purger.root(tree)
        new_parents = [twin.get(p, p) for p in parents]
        if len(parents) > 1 and any(p in has_new for p in parents):
            # this clone merged the new line into the old one: fold the merge if both sides are now one line
            uniq = list(dict.fromkeys(new_parents))
            if len(uniq) > 1:
                keep = set(repo.text("merge-base", "--independent", *uniq).split())
                uniq = [p for p in uniq if p in keep]
            new_parents = uniq
            if len(uniq) == 1:
                only = uniq[0]
                only_tree = tree_of.get(only) or split_commit(repo.read(only)[1])[0]
                if only_tree == new_tree:
                    twin[c] = only
                    res["merges_folded"] += 1
                    continue
        twin[c] = repo.write("commit", join_commit(new_tree, new_parents, rest, sep, body))
        tree_of[twin[c]] = new_tree
    res["commits_rewritten"] = len(twin)
    res["map"] = dict(twin)
    res["removed"] = dict(purger.removed)

    for ref, sha in targets:
        new = twin.get(sha)
        if new is None or new == sha:
            raise Fail(EXIT_CHECK, "%s holds the bad commit but has no twin" % ref)
        res["refs"].append({"ref": ref, "old": sha, "new": new})
    for wt in held:
        new = twin[wt["head"]]
        if not wt.get("branch"):
            res["detached"].append({"path": wt["path"], "old": wt["head"], "new": new})
        res["fix_worktrees"].append(wt["path"])

    # self-check: connected, BAD gone, nothing removed still reachable
    new_tips = sorted({r["new"] for r in res["refs"]} | {d["new"] for d in res["detached"]})
    feed = "\n".join(new_tips + ["^" + p for p in bad_parents]) + "\n"
    chk = repo.git("rev-list", "--objects", "--stdin", stdin=feed.encode("ascii"), ok=tuple(range(256)))
    if chk.returncode != 0:
        raise Fail(EXIT_CHECK, "the new history is not connected: " + chk.stderr.decode("utf-8", "replace")[:300])
    for line in chk.stdout.split(b"\n"):
        sha = line[:40].decode("ascii", "replace")
        if sha in purger.removed:
            where = line[41:].decode("utf-8", "replace") or "(a commit)"
            raise Fail(EXIT_CHECK, "object %s (removed at %s) is still reachable at %s: name that path too"
                       % (sha[:12], purger.removed[sha], where))
    for tip in new_tips:
        if is_ancestor(repo, bad, tip):
            raise Fail(EXIT_CHECK, "the bad commit is still an ancestor of new tip %s" % tip[:12])
    res["objects_written"] = repo.wrote
    res["seconds"] = round(time.time() - t0, 2)
    log("planned: %d ref(s), %d detached HEAD(s), %d commit(s) twinned of %d walked, %d merge(s) folded, "
        "%d object(s) written, %.1fs" % (len(res["refs"]), len(res["detached"]), len(twin), res["commits_walked"],
                                         res["merges_folded"], repo.wrote, res["seconds"]))
    return res


class DirLock:
    """A mkdir lock in the shape the commit sweep uses: the directory is the lock, holder and timestamp inside."""

    def __init__(self, path, wait_s: float):
        self.path, self.wait_s, self.held = path, wait_s, False

    def __enter__(self):
        if not self.path:
            return self
        end = time.time() + self.wait_s
        while True:
            try:
                os.mkdir(self.path)
                break
            except FileExistsError:
                if time.time() >= end:
                    raise Fail(EXIT_UNSAFE, "lock %s is held: nothing changed, run it again" % self.path)
                time.sleep(0.5)
        self.held = True
        for name, value in (("holder", NAME), ("timestamp", str(int(time.time())))):
            with open(os.path.join(self.path, name), "w") as fh:
                fh.write(value + "\n")
        return self

    def __exit__(self, *exc):
        if self.held:
            shutil.rmtree(self.path, ignore_errors=True)
        return False


def move_refs(repo: Repo, updates) -> None:
    """Point each ref at its new id, all or none. Fails whole when any ref no longer holds its old id."""
    if not updates:
        return
    feed = "".join("update %s %s %s\n" % (u["ref"], u["new"], u["old"]) for u in updates)
    p = repo.git("update-ref", "-m", NAME + ": twin without the purged path", "--stdin",
                 stdin=feed.encode("utf-8"), ok=tuple(range(256)))
    if p.returncode != 0:
        raise Fail(EXIT_MOVED, "a ref moved while the twins were written, so no ref was changed: "
                   + p.stderr.decode("utf-8", "replace").strip()[:400])


def fix_worktree(repo: Repo, path: str, paths) -> list:
    """Stage the removal of the paths and delete them from the working files. Returns what it deleted."""
    gone = []
    root = os.path.realpath(path)
    for p in paths:
        repo.git("rm", "--cached", "-r", "-f", "-q", "--ignore-unmatch", "--", p, cwd=path)
        target = os.path.realpath(os.path.join(root, *p.split("/")))
        if not target.startswith(root + os.sep):
            continue
        if os.path.isdir(target) and not os.path.islink(target):
            shutil.rmtree(target)
            gone.append(p)
        elif os.path.lexists(target):
            os.chmod(target, 0o644) if os.name == "nt" else None
            os.unlink(target)
            gone.append(p)
        else:
            continue
        parent = os.path.dirname(target)        # a directory left empty goes too, as git leaves none behind
        while parent.startswith(root + os.sep):
            try:
                os.rmdir(parent)
            except OSError:
                break
            parent = os.path.dirname(parent)
    return gone


def apply(repo: Repo, res: dict, lock_dir, lock_wait: float, log=say) -> None:
    if res["unsafe"]:
        raise Fail(EXIT_UNSAFE, "an operation is in progress, finish or abort it first: " + "; ".join(res["unsafe"]))
    with DirLock(lock_dir, lock_wait):
        res["deleted_files"] = {}
        for path in res["fix_worktrees"]:
            gone = fix_worktree(repo, path, res["paths"])
            if gone:
                res["deleted_files"][path] = gone
        move_refs(repo, res["refs"])
        failed = []
        for d in res["detached"]:
            p = repo.git("update-ref", "--no-deref", "-m", NAME + ": twin without the purged path", "HEAD",
                         d["new"], d["old"], cwd=d["path"], ok=tuple(range(256)))
            if p.returncode != 0:
                failed.append(d["path"])
        if failed:
            raise Fail(EXIT_MOVED, "a detached HEAD moved meanwhile, run it again: " + ", ".join(failed))
    log("applied: %d ref(s) and %d detached HEAD(s) moved, %d worktree(s) cleaned"
        % (len(res["refs"]), len(res["detached"]), len(res["fix_worktrees"])))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog=NAME, description="Take a path out of every commit that descends from one "
                                 "bad commit, changing no other commit id.")
    ap.add_argument("--repo", default=".", help="the repository (bare or a checkout); default: here")
    ap.add_argument("--bad", required=True, help="the commit that ADDED the path")
    ap.add_argument("--path", action="append", required=True, help="path to take out; repeat for more")
    ap.add_argument("--apply", action="store_true", help="move the refs and clean the worktrees (default: plan only)")
    ap.add_argument("--skip-ref", action="append", default=[], help="a ref or ref prefix to leave alone; repeatable")
    ap.add_argument("--mkdir-lock", default=None, help="hold this directory as a lock while refs and files change")
    ap.add_argument("--lock-wait", type=float, default=60.0, help="seconds to wait for --mkdir-lock (default 60)")
    ap.add_argument("--map-out", default=None, help="write 'old new' for every twinned commit to this file")
    ap.add_argument("--require-twin-on", default=None, metavar="REF",
                    help="change nothing unless REF already holds the twin of --bad (exit 6): the proof a clone "
                         "needs that the remote it follows made this same purge")
    args = ap.parse_args(argv)
    repo = None
    try:
        repo = Repo(args.repo)
        res = plan(repo, args.bad, args.path, tuple(DEFAULT_SKIP) + tuple(args.skip_ref),
                   proof_ref=args.require_twin_on)
        res["mode"] = "apply" if args.apply else "plan"
        if args.map_out and res["map"]:
            with open(args.map_out, "w") as fh:
                for old, new in res["map"].items():
                    fh.write("%s %s\n" % (old, new))
        if args.apply and (res["refs"] or res["detached"]):
            apply(repo, res, args.mkdir_lock, args.lock_wait)
        elif res["note"]:
            say(res["note"])
        out = {k: v for k, v in res.items() if k != "map"}
        print(json.dumps(out, indent=1, sort_keys=True))
        return EXIT_OK
    except Fail as e:
        say("REFUSED (exit %d): %s" % (e.code, e))
        return e.code
    finally:
        if repo is not None:
            repo.close()


if __name__ == "__main__":
    sys.exit(main())
