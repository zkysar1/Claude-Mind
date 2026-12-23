#!/usr/bin/env python3
"""tick_churn_merge.py -- merge one cache-modified agents/* file with the incoming version ().

The merge step of iteration-push.sh `_ip_tick_churn_ff`. That tick fast-forwards a box where no loop runs
around the tracked agents/* store files its own-cloud cache keeps modified. It used to copy each modified file
the incoming range also changes aside, check it out to HEAD, fast-forward, and copy the OLD local bytes back
over the merged file. A local copy that lacked the peers' newer rows then survived every tick as a modified
file, and whatever committed the tree next (the launcher's pre-launch commit, the self-heal commit) published
it as a commit that removes rows. Measured 2026-10-19 (g-115-12657): 8 such commits in 30 days over
agents/*/experience.jsonl, ids lost 98, 36, 7, 7, 81, 86, 196, 12; again 2026-10-26, 49 rows.

This script is called once per touched file, after the fast-forward has landed, and answers what to write:

    python3 tick_churn_merge.py --repo R --path P --base-rev OLD_HEAD --theirs-rev UPSTREAM \\
            --ours FILE_ASIDE --out FILE_MERGED
    stdout: one line  "<verdict>\\t<detail>"

    merged     exit 0  --out holds the merge; the caller writes it over git's file and checks its raw hash. When the
                       copy holds nothing the incoming version lacks, --out is the incoming bytes themselves (the
                       driver's re-sorted spelling of them would leave the file modified against HEAD for nothing).
    unchanged  exit 0  the merge adds and drops nothing the local copy does not already have (the healthy case:
                       the cache is as new as git). The caller puts the aside copy back byte for byte, so the
                       cache's baseline md5 still matches and its mirror keeps refreshing (rb-3399, rb-12724).
    conflict   exit 1  the driver refused. The caller leaves the incoming bytes in the worktree and keeps the
                       local copy in the iteration-push-tick-churn-* dir with its INDEX, for a person.
    skip       exit 2  no judgement possible (path absent or not a regular file in the incoming version, the
                       merge attribute unset, the named driver not registered on this clone, a crash). The
                       caller puts the aside copy back byte for byte, which is what the tick did before.

THE MERGE IS THE FILE'S OWN. `git check-attr merge` names the driver and `git config merge.<name>.driver` holds
its command, exactly as a real `git merge` reads them; this script runs that command with %O %A %B %P and does
not know what any driver does. A path with no merge attribute takes git's own text merge (`git merge-file`),
and `merge=union` its --union form. A driver the clone never registered is `skip`, not a guess: the
attribute alone is not the driver (guard-1290, check-merge-driver-registered.sh).

THE BASE IS NOT SIMPLY THE OLD HEAD. The local copy is not "HEAD plus local appends". Under own-cloud it is a
mirror of the store, and the case this exists for is a mirror OLDER than HEAD. A 3-way merge with the old
HEAD as base reads every row HEAD has and the copy lacks as a row the copy DELETED, and the id-keyed ledger
driver then drops it (measured, tests/test_tick_churn_merge.py: base = HEAD, copy missing e4 and e5, upstream
holding them -> the merge returns e1 e2 e3 e6 e7). That reproduces the bug through the fix. So, per file kind:

    *.jsonl            effective_base(): the old HEAD with every record that upstream still holds and the copy
                       lacks taken OUT, keyed by `id` (else by the line). Upstream's own deletions stand
                       (a record the old HEAD and the copy hold and upstream no longer does is dropped), an
                       edit the copy made to a record both hold still merges against HEAD's version, and a
                       record only the copy lacks is read as upstream's, never as the copy's deletion.
    journal day *.md   an EMPTY base. The section driver's own add/add case; it unions by heading, so a section
                       upstream holds and an older copy lacks is kept, and a same-heading divergence conflicts.
    anything else      the old HEAD blob, as git would.

THE COPY IS MERGED AS GIT STORES IT. The copy is the bytes on disk and the other two are blobs, and a Windows
checkout writes a `text=auto` file with CRLF line ends while its blobs hold LF. The text merges compare raw
lines, so no line of such a copy matched a line of either blob: the whole file was one conflict, and
`merge=union` keeps both sides of a conflict, so every row came back twice (measured 2026-12-05 on an agent's
skill-invocations.jsonl: +11876 lines, then +23772 over the file the first merge had doubled). So a copy that
holds CRLF is merged with LF line ends when neither blob holds a CRLF, the conversion git makes when it stores
the file, and a `merged` result is written in that form. A blob that holds CRLF itself is left as it is.

NO COMMIT HOLDS THE COPY. In a real merge a driver may let one side's wording go, because the commit that made
it still has it. Here the caller deletes the copy after a `merged`, so what the merge dropped would be gone. The
ledger driver is told so with MIND_MERGE_OURS_UNCOMMITTED=1, and it then leaves a document the agent also writes in
to git's own text merge: where that conflicts, the verdict is `conflict` and the copy is kept (g-378-19573).

"unchanged" IS DECIDED ON CONTENT, NOT ON BYTES. The ledger driver sorts and re-serialises (ensure_ascii), so
its result for a copy that already holds everything upstream added is often the same rows in another order or
spelling. Comparing bytes would rewrite the file, and a rewritten file no longer matches the cache's baseline
md5 (it reads as a local edit and the mirror freezes). Compared as multisets of canonical lines, that case is
`unchanged` and the copy goes back untouched.

Python 3.8+, standard library only, never writes outside --out and a temp dir beside it.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

MERGED, UNCHANGED, CONFLICT, SKIP = "merged", "unchanged", "conflict", "skip"
EXIT = {MERGED: 0, UNCHANGED: 0, CONFLICT: 1, SKIP: 2}
JOURNAL_DRIVER = "ayoai-journal-md"
REGULAR_MODES = ("100644", "100755")
# git's own values for the placeholders a driver command may use besides %O %A %B %P.
_FIXED_PLACEHOLDERS = {"L": "7", "S": "base", "X": "ours", "Y": "theirs"}


def _git(repo, *args, timeout=60):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, timeout=timeout)


def blob_at(repo, rev, path):
    """The bytes of a REGULAR file at rev, or None: absent, a directory, a symlink or a submodule."""
    p = _git(repo, "ls-tree", "-z", rev, "--", path)
    if p.returncode != 0 or not p.stdout:
        return None
    meta, _, name = p.stdout.rstrip(b"\0").partition(b"\t")
    try:
        mode, kind, sha = meta.decode("ascii").split()
    except ValueError:
        return None
    if kind != "blob" or mode not in REGULAR_MODES or name.decode("utf-8", "surrogateescape") != path:
        return None
    c = _git(repo, "cat-file", "blob", sha)
    return c.stdout if c.returncode == 0 else None


def merge_attr(repo, path):
    """The value git resolves for the `merge` attribute of path: a driver name, 'unspecified', 'set',
    'unset', or None when git could not answer."""
    p = _git(repo, "check-attr", "-z", "merge", "--", path)
    parts = p.stdout.split(b"\0")
    if p.returncode != 0 or len(parts) < 3:
        return None
    return parts[2].decode("utf-8", "replace")


def driver_command(repo, name):
    p = _git(repo, "config", "--get", f"merge.{name}.driver")
    return p.stdout.decode("utf-8", "replace").strip() or None


def expand(template, base, ours, theirs, path):
    """Substitute a driver command the way git does: %O %A %B %P quoted for the shell, %% a percent sign."""
    subs = dict(_FIXED_PLACEHOLDERS, O=base, A=ours, B=theirs, P=path)
    out, i = [], 0
    while i < len(template):
        c = template[i]
        if c == "%" and i + 1 < len(template):
            n = template[i + 1]
            if n == "%":
                out.append("%")
                i += 2
                continue
            if n in subs:
                out.append(shlex.quote(subs[n]))
                i += 2
                continue
        out.append(c)
        i += 1
    return "".join(out)


def _canon(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def line_key(line):
    """What names a line across the three versions: a JSON object's `id`, else the object, else the text."""
    s = line.strip()
    if not s:
        return None
    try:
        obj = json.loads(s)
    except ValueError:
        return ("raw", s)
    if isinstance(obj, dict) and "id" in obj:
        return ("id", _canon(obj["id"]))
    return ("canon", _canon(obj))


def effective_base(base, ours, theirs):
    """The old HEAD without the records upstream still holds and the local copy lacks (module docstring)."""
    in_ours = {k for k in (line_key(x) for x in ours.splitlines()) if k is not None}
    in_theirs = {k for k in (line_key(x) for x in theirs.splitlines()) if k is not None}
    kept = []
    for line in base.splitlines(keepends=True):
        k = line_key(line)
        if k is not None and k in in_theirs and k not in in_ours:
            continue
        kept.append(line)
    return b"".join(kept)


def _canon_line(line):
    s = line.strip()
    if not s:
        return None
    try:
        return _canon(json.loads(s))
    except ValueError:
        return s.decode("utf-8", "surrogateescape")


def line_multiset(data):
    return Counter(k for k in (_canon_line(x) for x in data.splitlines()) if k is not None)


def same_content(a, b):
    return line_multiset(a) == line_multiset(b)


def _base_for(path, driver, base, ours, theirs):
    if path.endswith(".md") and driver == JOURNAL_DRIVER:
        return b"", "empty base (section union)"
    if path.endswith(".jsonl"):
        return effective_base(base, ours, theirs), "effective base"
    return base, "old HEAD as base"


def _run(argv, cwd, timeout):
    env = {**os.environ, "MIND_MERGE_OURS_UNCOMMITTED": "1"}  # module docstring: no commit holds the copy
    return subprocess.run(argv, cwd=str(cwd), capture_output=True, timeout=timeout, env=env)


def decide(repo, path, base_rev, theirs_rev, ours, timeout=120):
    """(verdict, detail, merged bytes or None). Never raises for an ordinary input."""
    base = blob_at(repo, base_rev, path)
    theirs = blob_at(repo, theirs_rev, path)
    if base is None or theirs is None:
        return SKIP, "not a regular file in both the old HEAD and the incoming version", None
    if b"\r\n" in ours and b"\r\n" not in base and b"\r\n" not in theirs:
        ours = ours.replace(b"\r\n", b"\n")  # the copy as git stores it (module docstring)
    if ours == theirs:
        return UNCHANGED, "the local copy equals the incoming version", None
    attr = merge_attr(repo, path)
    if attr is None:
        return SKIP, "git check-attr merge failed", None
    if attr in ("unset", "binary"):
        return SKIP, f"merge attribute is {attr}, so the file is not mergeable", None
    builtin = attr in ("unspecified", "set", "text", "union")
    command = None if builtin else driver_command(repo, attr)
    if not builtin and not command:
        return SKIP, f"merge driver {attr} is not registered on this clone (guard-1290)", None
    base_for, how = _base_for(path, attr, base, ours, theirs)
    name = attr if not builtin or attr == "union" else "git text merge"
    with tempfile.TemporaryDirectory(prefix="tick-churn-merge-") as td:
        w = Path(td)
        bf, of, tf = w / "base", w / "ours", w / "theirs"
        bf.write_bytes(base_for)
        of.write_bytes(ours)
        tf.write_bytes(theirs)
        try:
            if builtin:
                argv = ["git", "-C", str(repo), "merge-file", "-p"] + (["--union"] if attr == "union" else []) \
                    + [of.as_posix(), bf.as_posix(), tf.as_posix()]
                p = _run(argv, repo, timeout)
                rc, merged = p.returncode, p.stdout
            else:
                shell = shutil.which("sh") or shutil.which("bash")
                if not shell:
                    return SKIP, "no sh on PATH to run the merge driver", None
                cmd = expand(command, bf.as_posix(), of.as_posix(), tf.as_posix(), path)
                p = _run([shell, "-c", cmd], repo, timeout)
                rc, merged = p.returncode, of.read_bytes()
        except subprocess.TimeoutExpired:
            return SKIP, f"{name} timed out after {timeout}s", None
        except OSError as e:
            return SKIP, f"{name} could not run: {e}", None
    if rc != 0:
        tail = p.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
        return CONFLICT, f"{name} rc={rc} ({how}): {tail[0][:200]}".rstrip(": "), None
    if not merged and ours and theirs:
        return CONFLICT, f"{name} returned an empty result for two non-empty files ({how})", None
    if same_content(merged, ours):
        return UNCHANGED, f"{name} adds and drops nothing the local copy lacks ({how})", None
    if same_content(merged, theirs):
        merged, how = theirs, f"{how}, incoming bytes"  # nothing local-only to keep: the file is clean against HEAD again
    co, cm = line_multiset(ours), line_multiset(merged)
    added, dropped = sum((cm - co).values()), sum((co - cm).values())
    return MERGED, f"{name} ({how}): +{added} -{dropped} line(s) against the local copy", merged


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--path", required=True, help="repo-relative POSIX path")
    ap.add_argument("--base-rev", required=True, help="the HEAD before the fast-forward")
    ap.add_argument("--theirs-rev", required=True, help="the incoming ref")
    ap.add_argument("--ours", required=True, help="the local copy, set aside byte for byte")
    ap.add_argument("--out", required=True, help="written only for the `merged` verdict")
    ap.add_argument("--timeout", type=int, default=120)
    a = ap.parse_args(argv)
    try:
        ours = Path(a.ours).read_bytes()
        verdict, detail, merged = decide(a.repo, a.path, a.base_rev, a.theirs_rev, ours, a.timeout)
        if verdict == MERGED:
            Path(a.out).write_bytes(merged)
    except Exception as e:  # a tick must never die on its helper: skip puts the old bytes back
        verdict, detail = SKIP, f"{type(e).__name__}: {e}"
    print(f"{verdict}\t{' '.join(str(detail).split())}")
    return EXIT[verdict]


if __name__ == "__main__":
    sys.exit(main())
