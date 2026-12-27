#!/usr/bin/env python3
"""wip_commit_gate.py: an unfinished change of framework code must not travel to main ().

WHY. On 2026-12-25 a worker committed another goal's unfinished change of the goal store's layout as "wip: ..."
to get past the uncommitted-work gate. It went to main with the next push, and for minutes no agent could
claim, close or update a goal (g-374-17839).

WHAT. A commit whose subject opens with the word wip and that changes a file under core/, .claude/ or
mind_api/ (a merge commit: a file that differs from every parent). Three places ask:
  --commit-msg-file F  at the commit itself (Gate M5 of core/githooks/commit-msg). Nothing has to be
                       undone yet, so this is where it should stop.
  --pre-push           in a push to main or to a worker's carrier ref (core/githooks/pre-push; git's own
                       lines on stdin), for a commit made where the first check did not run.
  --range A..B         what a merge of B into A would bring (worker-ref-consume.sh --merge and --port, and
                       the drain plan). Merged, it would stop the next push of the checkout that merged it.
                       --only P: a file that is carried alone.
And --take-out makes one commit that undoes what the next push would be refused for, and nothing else.

WHAT CLEARS ONE that is a commit already:
  - its change would not travel: to undo it now would change none of these files (a later commit took it
    back), or only files that are as origin's main (or A) has them, or had them where the histories part.
    Then only history travels. (The commit of that night came to main a second time at 05:55:09Z, in
    713b14f8bb, a merge that held the repaired file.)
  - it is the way back from an earlier one: it leaves the file as the last finished commit left it. (One that
    an override line calls finished is a finished one: the way back from it needs a line of its own.)
  - a later commit reverts it, by git's own line "This reverts commit <sha>"; --take-out writes it too.
  - a later commit has the line `wip-commit-override: <sha> <why>`, for a change that was finished since.
At the commit itself the line is `wip-commit-override: <why>`. The use of either is written to
world/override-bypass-ledger.jsonl like that of the hook's other gates.

What a main that this checkout knows holds already is never asked about: nobody can take it out of that
history. NOT SEEN: lines that a later commit, under a subject of its own, wrote into another file.

HOW. "To undo" is git's own three-way merge, worked out in the object store (undo() below), so a rename, a
mode and a binary file are followed as `git revert` follows them. Needs git 2.41.

FAIL-OPEN (guard-1562): a git error lets the commit or the push go, with a WARN, because a check that
refuses on its own fault would stop every push. For a push and a range only exit 3 refuses, so a crash
of this file (exit 1) never does.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import posixpath
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

GATE_ID = "wip-commit-gate"
TAG = "[wip-commit-gate]"
SUBJECT_RE = re.compile(r"^\s*[\[(]?wip\b(?!-commit)", re.IGNORECASE)  # not this gate's own name
PATHS = ("core", ".claude", "mind_api")
TRAILER_RE = re.compile(r"^\s*wip-commit-override:\s*(.*?)\s*$", re.IGNORECASE | re.MULTILINE)
REVERT_RE = re.compile(r"This reverts commit ([0-9a-f]{7,64})")
SHA_WHY_RE = re.compile(r"^([0-9a-f]{7,64})\s+(.*)$")
MIN_WHY = 12
REFUSED = 3
GIT_TIMEOUT_S = 60
PARK = "bash core/scripts/park-change.sh <its goal id> <file>..."
TAKE_OUT = "py -3 core/scripts/wip_commit_gate.py --take-out"
BRING_BACK = "git show --binary %s -- core .claude mind_api | git apply"
CONSUME = "bash core/scripts/worker-ref-consume.sh"
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"  # git's own name for it, in every repository


def git(repo, *args, data: str = None, index=None, timeout: int = GIT_TIMEOUT_S) -> str:
    """git's stdout, every byte kept (surrogateescape), so that a patch can be handed back as `data`."""
    r = subprocess.run(["git", "--literal-pathspecs", "-C", str(repo), *args], capture_output=True,
                       timeout=timeout, input=None if data is None else data.encode("utf-8", "surrogateescape"),
                       env=dict(os.environ, GIT_INDEX_FILE=str(index)) if index else None)
    if r.returncode != 0:
        raise RuntimeError("git %s rc=%d: %s" % (
            args[0], r.returncode, r.stderr.decode("utf-8", "replace").strip()))
    return r.stdout.decode("utf-8", "surrogateescape")


def _ask(repo, *args) -> str:
    """For a question that git may answer with a plain no: its answer, or ""."""
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, timeout=GIT_TIMEOUT_S)
    return r.stdout.decode("utf-8", "surrogateescape").strip() if r.returncode == 0 else ""


def _split_z(out: str) -> list:
    return [p for p in out.split("\0") if p]


def in_progress(repo) -> str:
    """What git has not finished in this checkout, or ""."""
    for what in ("MERGE", "CHERRY_PICK", "REVERT"):
        if _ask(repo, "rev-parse", "-q", "--verify", what + "_HEAD"):
            return what.lower().replace("_", "-")
    return ""


def _is_reason(text: str) -> bool:
    return len(text) >= MIN_WHY  # the `<why>` of a printed line is shorter


def _differ(repo, a, b, paths) -> set:
    """The files under `paths` that are not the same in `a` and `b`."""
    return set(_split_z(git(repo, "diff-tree", "-r", "--name-only", "--no-renames", "-z", a, b, "--", *paths)))


def undo(repo, tip, sha) -> tuple:
    """(tree, files in conflict, git's words for them): `tip` with the change of `sha` undone. No file, index or
    ref is touched. The repo's merge drivers are left out (--attr-source): one that keeps the lines of both
    sides would undo nothing."""
    r = subprocess.run(["git", "-C", str(repo), "--attr-source=" + EMPTY_TREE, "merge-tree", "--write-tree",
                        "--name-only", "-z", "--merge-base=" + sha, tip, sha + "^1"],
                       capture_output=True, timeout=GIT_TIMEOUT_S)
    names, _, words = r.stdout.decode("utf-8", "surrogateescape").partition("\0\0")
    tree, *clash = _split_z(names) or [""]
    if r.returncode not in (0, 1) or not re.fullmatch(r"[0-9a-f]{40,64}", tree):  # rc 1 is also a bad name
        raise RuntimeError("git merge-tree rc=%d: %s" % (r.returncode, r.stderr.decode("utf-8", "replace").strip()))
    words = re.sub(r"\b([0-9a-f]{10})[0-9a-f]{30,}\b", r"\1", words)
    return tree, set(clash), re.findall(r"CONFLICT \([^\0\n]*\): [^\0\n]*", words)


def _messages(repo, *which) -> dict:
    """{sha: its whole message} of the commits that `git log` finds."""
    found = {}
    for rec in git(repo, "log", "--format=%H%x1f%B%x1e", *which).split("\x1e"):
        sha, _, body = rec.strip("\n").partition("\x1f")
        if sha:
            found[sha] = body
    return found


def _called_finished(sha: str, messages: dict) -> bool:
    """By the override line of its own message, or by one in another message that names it."""
    return any(map(_is_reason, TRAILER_RE.findall(messages.get(sha, "")))) or any(
        sha.startswith(m.group(1)) and _is_reason(m.group(2))
        for by, body in messages.items() if by != sha
        for m in filter(None, map(SHA_WHY_RE.match, TRAILER_RE.findall(body))))


def way_back(repo, sha, path) -> bool:
    """Whether `sha` leaves the file as the last finished commit before it left it: one that is no wip commit, or
    one that an override line calls finished. That is the repair of a half-done change: on 2026-12-25 the half
    was on main and the way back was not."""
    lines = None
    for line in git(repo, "log", "-50", "--format=%H%x09%s", sha + "^1", "--", path).splitlines():
        by, _, subject = line.partition("\t")
        if SUBJECT_RE.match(subject):
            if lines is None:
                lines = _messages(repo, "-i", "--grep=wip-commit-override:", sha + "^1")
            if not _called_finished(by, lines):
                continue
        return not _differ(repo, by, sha, [path])
    return not git(repo, "ls-tree", sha, "--", path)  # only unfinished commits ever had the file


def half_on_main(repo, files) -> str:
    """The unfinished commit of origin's main that is still in effect in one of `files`, as far as git can tell, or
    "". All of them are asked: a file may have had another name then, and undo() follows it."""
    main = "refs/remotes/origin/main"
    log = [line.partition("\t") for line in _ask(repo, "log", "--format=%H%x09%s", main, "--", *PATHS).splitlines()]
    half = [sha for sha, _, subject in log if SUBJECT_RE.match(subject)]
    lines = _messages(repo, "-i", "--grep=wip-commit-override:", main) if half else {}
    for sha in half:
        if not _called_finished(sha, lines):
            tree, clash, _ = undo(repo, main, sha)
            if clash & set(files) or _differ(repo, main, tree, files):
                return sha
    return ""


def unfinished(repo, tip, have=()) -> list:
    """[(sha, subject, [files])], oldest first: the commits of `tip` that the rule refuses, each with the files
    its change is in now (a later commit may have renamed one). `have`: what the other side holds, beside
    origin's main. What any main holds that this checkout knows is history, and not asked about."""
    known = [*have, *git(repo, "for-each-ref", "--format=%(objectname)", "refs/remotes/*/main").split()]
    revs = [tip, "--not", *known]
    hits = []
    log = git(repo, "log", "--topo-order", "--reverse", "--format=%H%x09%P%x09%s", *revs)
    for line in filter(None, log.split("\n")):
        sha, parents, subject = line.split("\t", 2)
        if SUBJECT_RE.match(subject):
            paths = _split_z(git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "-c", "--root",
                                 "-z", sha, "--", *PATHS))
            if paths:
                hits.append((sha, len(parents.split()), subject, set(paths)))
    if not hits:
        return []
    messages = _messages(repo, *revs)
    there = [*have, *_ask(repo, "rev-parse", "-q", "--verify", "refs/remotes/origin/main").split()]
    sides = [side for one in there for side in (one, _ask(repo, "merge-base", one, tip)) if side]

    def undone(sha: str) -> bool:
        """Reverted in the range, and the revert was not itself reverted there."""
        return any(sha.startswith(named) and not undone(by)
                   for by, body in messages.items() if by != sha
                   for named in REVERT_RE.findall(body))

    found = []
    for sha, parents, subject, paths in hits:
        if undone(sha) or _called_finished(sha, messages):
            continue
        left = paths
        if parents:
            tree, clash, _ = undo(repo, tip, sha)
            left = {p for p in clash if p.split("/")[0] in PATHS} | _differ(repo, tip, tree, PATHS)
            if parents > 1:  # what the merge brought from its other side is not its own change
                left &= paths
        for side in sides:
            left = left and _differ(repo, side, tip, left)
        left = {p for p in left if not (parents and p in paths and way_back(repo, sha, p))}
        if left:
            found.append((sha, subject, sorted(left)))
    return found


def _files(paths: list) -> str:
    return paths[0] + (" and %d more" % (len(paths) - 1) if len(paths) > 1 else "")


def describe(hits: list) -> str:
    return "\n".join('  %s "%s" changes %s' % (sha[:10], subject[:90], _files(paths))
                     for sha, subject, paths in hits)


def _say_so(what: str, shas: list) -> str:
    return '    git commit --only --allow-empty -m "<goal id>: <%s>"%s' % (
        what, "".join(' -m "wip-commit-override: %s <why>"' % sha[:10] for sha in shas))


def _bring_back(hits: list) -> str:
    return "    " + BRING_BACK % " ".join(sha[:10] for sha, _, _ in hits)


def push_refusal(ref: str, hits: list, elsewhere: str) -> str:
    """The commits are in this repository. `elsewhere`: the pushed commit, when it is not the one checked out."""
    return "\n".join([
        "%s REFUSED for the push to %s: %d unfinished change(s) of framework code would go with it:" % (
            TAG, ref, len(hits)),
        describe(hits),
        "  Every machine runs main within minutes.",
        "  Not finished? Take it out%s, then push again:" % (
            " in a checkout of %s (this one is on another commit)" % elsewhere[:10] if elsewhere else ""),
        "    " + TAKE_OUT,
        "  It makes one commit that undoes only this. The change stays in the history: write its sha on its",
        "  goal, and the next holder gets it back with",
        _bring_back(hits),
        "  Finished since? Then say so instead:",
        _say_so("what it does now", [h[0] for h in hits]),
    ])


def range_refusal(rng: str, ref: str, hits: list, carried_alone: bool) -> str:
    """The commits are on the ref and not in this checkout, so nothing here can take them out."""
    return "\n".join([
        "%s REFUSED for %s: %d unfinished change(s) of framework code would come along:" % (TAG, rng, len(hits)),
        describe(hits),
        "  Only the checkout that made them can take them out, with",
        "    " + TAKE_OUT,
        "  and a new push of the ref.",
        *(["  Until then carry other files only."] if carried_alone else [
            "  Its Body is gone? --drain names the newest commit before them that merges clean, for --merge "
            "%s --tip <commit>." % ref,
            "  What is finished above them goes file by file:",
            "    %s --port %s --wanted <file> [--wanted <file> ...]" % (CONSUME, ref)])])


def commit_refusal(subject: str, paths: list, note: str) -> str:
    lines = [
        '%s REFUSED: "%s" changes framework code (%s).' % (TAG, subject[:90], _files(paths)),
        "  A commit goes to main with the next push, and every machine runs main within minutes. An",
        "  unfinished change has no place there: on 2026-12-25 one stopped every goal write for minutes.",
        "  - Finished? Commit it under a subject that says what it does.",
        "  - Not finished, or another goal's? Keep it without a commit:",
        "      " + PARK,
        "    It saves the change as a patch with that goal and puts the file back as it is in HEAD. Then go",
        "    on with your own goal. (A new file can stay where it is: nobody gets it without a commit.)",
        "  - It has to land under this subject? Add one line to the message:",
        "      wip-commit-override: <why>",
    ]
    if note:
        lines.append("  NOTE: " + note)
    return "\n".join(lines)


def _write_ledger(why: str, subject: str, what: list) -> str:
    """The audit record of a used override, in the shape of the hook's other gates. "" or a WARN reason."""
    try:
        from _fileops import locked_append_jsonl
        from _paths import WORLD_DIR
        if not WORLD_DIR:
            raise RuntimeError("WORLD_DIR unresolved")
        locked_append_jsonl(Path(WORLD_DIR) / "override-bypass-ledger.jsonl", {
            "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "gate": GATE_ID,
            "override_token": hashlib.sha1(why.encode("utf-8", "replace")).hexdigest()[:12],
            "justification": why[:1000],
            "agent": os.environ.get("MIND_AGENT") or None,
            "session_id": os.environ.get("MIND_SID") or None,
            "context": {"caller": "core/githooks/commit-msg", "commit_subject": subject[:200],
                        "paths": what[:25]},
        })
        return ""
    except Exception as exc:  # noqa: BLE001 - the audit must not stop the commit
        return "audit append failed: %s" % exc


def commit_msg(repo, msg_file: str, out=sys.stderr) -> int:
    """1 refuses (the hook's _gate reads any non-zero exit as a refusal), 0 allows."""
    message = Path(msg_file).read_text(encoding="utf-8", errors="replace")
    lines = [ln for ln in message.splitlines() if not ln.startswith("#")]
    subject = next((ln.strip() for ln in lines if ln.strip()), "")
    whys = TRAILER_RE.findall("\n".join(lines))

    def accept(why: str, what: list) -> None:
        warn = _write_ledger(why, subject, what)
        print("%s OVERRIDE accepted (%s)%s" % (TAG, why[:120], " WARN: " + warn if warn else ""), file=out)

    if not SUBJECT_RE.match(subject):
        for why in whys:  # an earlier commit was finished since
            m = SHA_WHY_RE.match(why)
            if m and _is_reason(m.group(2)):
                accept(m.group(2), ["commit " + m.group(1)])
            else:
                print("%s WARN: the line \"wip-commit-override: %s\" clears nothing. It needs the sha of the commit "
                      "and a reason of %d characters or more." % (TAG, why[:80], MIN_WHY), file=out)
        return 0
    paths = _split_z(git(repo, "diff", "--cached", "--name-only", "--no-renames", "-z", "--", *PATHS))
    if paths and in_progress(repo) == "merge":  # what the other side brings is not this commit's change
        theirs = set(_split_z(git(repo, "diff", "--cached", "--name-only", "--no-renames", "-z", "MERGE_HEAD",
                                  "--", *PATHS)))
        paths = [p for p in paths if p in theirs]
    if not paths:
        return 0
    why = next(filter(_is_reason, whys), "")
    if why:
        accept(why, paths)
        return 0
    print(commit_refusal(subject, paths, "the override line needs a reason of %d characters or more"
                         % MIN_WHY if whys else ""), file=out)
    return 1


def pre_push(repo, lines, out=sys.stderr) -> int:
    """git's pre-push lines: <local ref> <local oid> <remote ref> <remote oid>."""
    refused = []
    for line in lines:
        fields = line.split()
        if len(fields) != 4:
            continue
        _, local, ref, _ = fields
        if not local.strip("0") or not (ref == "refs/heads/main" or ref.startswith("refs/workers/")):
            continue
        hits = unfinished(repo, local)
        if hits:
            refused.append((ref, hits))
            here = _ask(repo, "rev-parse", "-q", "--verify", "HEAD")
            print(push_refusal(ref, hits, "" if local == here else local), file=out)
    if not refused:
        return 0
    try:
        from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv
        subprocess.run(bash_cmd(str(HERE / "gate-log.sh"), GATE_ID, "block",
                                "--caller", "core/githooks/pre-push", "--trigger",
                                ", ".join(h[0][:10] for _, hs in refused for h in hs)[:200]),
                       capture_output=True, timeout=20)
    except Exception:  # noqa: BLE001 - telemetry only
        pass
    return REFUSED


def in_range(repo, rng: str, ref: str, only: list, out=sys.stderr) -> int:
    have, _, tip = rng.partition("..")
    only = {posixpath.normpath(p) for p in only}
    hits = [(sha, subject, left) for sha, subject, paths in unfinished(repo, tip, [have])
            for left in [[p for p in paths if not only or p in only]] if left]
    if not hits:
        return 0
    print(range_refusal(rng, ref or tip, hits, bool(only)), file=out)
    return REFUSED


def take_out(repo, lines=(), out=sys.stderr) -> int:
    """One commit that undoes the changes the next push would be refused for, and nothing else: not the
    rest of those commits (a goal ledger's row, say), and nothing that is staged or edited beside them.
    Worked out in the object store first, so what cannot be done leaves everything as it is."""
    repo = git(repo, "rev-parse", "--show-toplevel").rstrip("\n")
    hits = unfinished(repo, "HEAD")
    if not hits:
        print("%s nothing to take out: no unfinished change of framework code would go with a push." % TAG, file=out)
        return 0

    def no(why: str) -> int:
        print("%s NOT TAKEN OUT, nothing was changed: %s" % (TAG, why), file=out)
        return 1

    busy = in_progress(repo)
    if busy:
        return no("a %s is not finished in this checkout. Finish it first." % busy)
    head = at = git(repo, "rev-parse", "HEAD").strip()
    index = Path(repo) / git(repo, "rev-parse", "--git-path", "wip-take-out.%d.index" % os.getpid()).strip()
    taken = []
    try:
        while hits:  # the newest first, then ask again: an older one can lie under it
            sha, subject, files = hits[-1]
            tree, stuck = "", "git cannot undo it by itself: it is a merge, or the first commit"
            half = half_on_main(repo, files)
            if half:
                stuck = ("main holds another wip commit on the same file, %s, and git cannot say that nothing of it is left "
                         "there. This one may be its repair, which has to go to main. Look at both: git show %s"
                         % (half[:10], half[:10]))
            elif len(_ask(repo, "rev-parse", sha + "^@").split()) == 1:
                tree, clash, why = undo(repo, at, sha)
                clash &= set(files)
                stuck = "git cannot undo it by itself: " * bool(clash) + "; ".join(
                    words for words in why if any(p in words for p in clash))
            if stuck:
                return no("%s \"%s\": %s\n  Not finished? Take its change out of the files by hand and commit that. "
                          "Then say so, or that it is finished, and run this again:\n%s"
                          % (sha[:10], subject[:90], stuck, _say_so("what was done", [sha])))
            git(repo, "read-tree", at, index=index)
            git(repo, "restore", "--staged", "--source=" + tree, "--", *files, index=index)
            at = git(repo, "commit-tree", "-p", at, "-m", "This reverts commit %s." % sha,
                     git(repo, "write-tree", index=index).strip()).strip()
            taken.insert(0, hits[-1])
            hits = unfinished(repo, at)
    finally:
        index.unlink(missing_ok=True)
    files = sorted(_differ(repo, head, at, PATHS))
    patch = git(repo, "diff-tree", "-p", "--binary", "--no-renames", head, at, "--", *files)
    in_place = not (git(repo, "diff-index", "--cached", "--name-only", at, "--", *files)
                    or git(repo, "diff", "--name-only", "--", *files))  # a run before this one was cut short
    if not in_place:
        if git(repo, "status", "--porcelain", "--ignored", "--", *files).strip():
            return no("these files have edits that are not committed: %s. Commit your own, or park another goal's "
                      "(%s), then run this again." % (", ".join(files), PARK))
        git(repo, "apply", "--index", "--whitespace=nowarn", "-", data=patch)
    try:
        git(repo, "commit", "-q", "--only",
            "-m", "Take an unfinished change out again (%s)" % ", ".join(h[0][:10] for h in taken),
            "-m", "\n".join("This reverts commit %s." % h[0] for h in taken)
            + "\nOnly its change of framework code (wip_commit_gate.py --take-out).",
            *(part for line in lines for part in ("-m", line)), "--", *files,
            timeout=900)  # the hooks of a commit are slow on a busy machine
    except RuntimeError as exc:
        git(repo, "apply", "-R", "--index", "--whitespace=nowarn", "-", data=patch)
        return no("the commit was refused. A line that a hook asks for in the message goes in with --line \"<that "
                  "line>\".\n%s" % str(exc)[-2000:])
    print("%s taken out in %s: %s.\n%s\n  Push again. The change stays in the history: write the sha on the goal it "
          "belongs to. The next holder gets it back with\n%s"
          % (TAG, git(repo, "rev-parse", "--short=10", "HEAD").strip(), ", ".join(files), describe(taken),
             _bring_back(taken)), file=out)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=".")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--commit-msg-file")
    mode.add_argument("--pre-push", action="store_true")
    mode.add_argument("--range", metavar="A..B")
    mode.add_argument("--take-out", action="store_true")
    ap.add_argument("--ref", default="", help="with --range: the ref as it was named, for the printed commands")
    ap.add_argument("--line", action="append", default=[], help="with --take-out: one more line for its message")
    ap.add_argument("--only", action="append", default=[], metavar="PATH")
    args = ap.parse_args(argv)
    if args.take_out:
        try:
            return take_out(args.repo, args.line)
        except Exception as exc:  # noqa: BLE001 - a person or an agent ran it and has to know
            print("%s NOT TAKEN OUT (%s: %s); look at git status before you go on"
                  % (TAG, type(exc).__name__, str(exc)[:300]), file=sys.stderr)
            return 1
    try:
        if args.commit_msg_file:
            return commit_msg(args.repo, args.commit_msg_file)
        if args.pre_push:
            return pre_push(args.repo, sys.stdin.read().splitlines())
        return in_range(args.repo, args.range, args.ref, args.only)
    except Exception as exc:  # noqa: BLE001 - fail-open, see the header
        print("%s WARN: not checked (%s: %s)" % (TAG, type(exc).__name__, str(exc)[:200]), file=sys.stderr)
        return 0


if __name__ == "__main__":
    sys.exit(main())
