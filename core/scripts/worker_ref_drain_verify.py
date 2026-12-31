#!/usr/bin/env python3
"""The pre-merge verification of the one-invocation carrier drain (, unit a, part a1).

The plan (`worker_ref_drain.py plan --save FILE`) names the tree the drain would merge: `planned.tree`, the
chained preview of every tip it cleared, and `planned.pre`, the HEAD it was made on. Before the merge commit
deploys any of that code, this answers the hand protocol's question: does the planned tree introduce a red
that the tree it replaces does not have?

  snapshot    `git archive` of planned.tree into a temp dir OUTSIDE the repo, made a one-commit repository
              of its own (no remote, no link to this one; code that asks git about itself needs one), with the
              agent's local-paths.conf copied in and no daemon port file: the run cannot move HEAD, the index
              or the daemon this box serves from
  blast list  the test files the merge's changed paths reach: the scoped runner's own selection (the
              SNAPSHOT's run-scoped-suite.py --list-only) plus the test files the merge ADDED or MODIFIED,
              which that runner never selects (it maps source -> test)
  referrers   a source file the merge DELETES has no content to test: a file of the planned tree that still
              names it is reported instead (run-scoped-suite.py find_referrers, g-306-847)
  one run     the whole list in ONE pytest process inside the snapshot, in a hermetic env
  control     only when that run is red: the SAME list on a snapshot of planned.pre. A red is NEW when the
              control does not have it, STANDING when both trees do. Each arm's own snapshot path
              reads <snapshot> in its ids, so one test compares equal across the two directories

CLI:  worker_ref_drain_verify.py --repo R --plan FILE [--json] [--keep] [--max-files N] [--timeout S]

Verdicts, in the family of the landing check (the strongest reason decides):
  CLEAN        exit 0  a non-empty list ran green, or every red it had is STANDING; or the merge only
                       deletes source files that no file of the planned tree names, so nothing was to run
  STOP         exit 1  a red is NEW, or reds exist that could not be attributed
  UNMEASURED   exit 2  nothing was proven: no tree, no list, no run, a count that does not reconcile, a
                       changed source file no test reaches, a deleted one that a file still names, or HEAD
                       moved under the run
  no verdict   exit 4  a refusal or an internal fault. NEVER a verdict: read the message
Exit 0 is the only code that lets the drain go on.

It writes no repository file and changes no ref. Its only writes are the two snapshots, which it creates
under the temp dir and removes before it returns (--keep leaves them for inspection). SIGINT, SIGTERM and
SIGHUP are caught: the pytest process group is killed, the snapshots are removed and the exit is 4. SIGKILL
cannot be caught, so a verifier killed that way (a background-task time limit did it once, measured) leaves
its snapshot under the temp dir, named ayoai-drain-verify-*; nothing else of it keeps running.

STANDING is evidence about the merge, not about the repo: a red that is identical on both snapshots was not
caused by the merge, and was not shown to exist in the live tree either (rb-13235, rb-13159). It never
blocks, it is counted beside the verdict, and the test it names cannot tell whether the merge broke what it
covers. The post-merge checks (`worker_ref_drain_post.py`) run the tests live after the merge.

TEST-ONLY seams: none. The knobs WORKER_REF_VERIFY_MAX_FILES and WORKER_REF_VERIFY_TIMEOUT_S set the
defaults of --max-files and --timeout.

Rationale (WHY a snapshot, one run, a control only on reds, no daemon port, what is NOT covered):
core/config/rationale/worker-ref-drain-verify.md
"""
import argparse
import importlib.util
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import worker_ref_drain as wd  # noqa: E402  (the plan's own constants and git readers: one source)

CODE_PATHS = wd.CODE_PATHS
OID_RE = wd.OID_RE
TEST_RE = re.compile(r"(^|/)(test_[^/]+|[^/]+_test)\.py$")     # pytest's own default python_files
RANK = {"CLEAN": 0, "UNMEASURED": 1, "STOP": 2}
VERDICT_RC = {"CLEAN": 0, "STOP": 1, "UNMEASURED": 2}
RC_FAULT = 4

ROOT_PREFIX = "ayoai-drain-verify-"
SELECT_TIMEOUT_S = 300
# Per pytest run. The scoped tier's old 1800 s "fast tier" bound cut the measured arms of the
# 2026-12-22 drain (occ552, 306-file blast list): planned 2398 s, control 2370 s — both would have
# ended UNMEASURED run-timeout with no verdict. 3000 s clears the measured 2398 s with ~25% margin and
# stays under the drain claim's stale window (worker-ref-consume.sh, OWNERSHIP_STALE_SECONDS=3900 s),
# so no arm outlives the claim even without the heartbeat ticker.
RUN_TIMEOUT_S = 3000
MAX_FILES = 450             # the widest blast list measured as one honest run was 426 files (~22 min)
LIST_CAP = 60               # ids named in a text line; the JSON carries the full sets

# A mock-based storage test does not intercept a custom endpoint, so a shell that carries these names
# sends fake-credential calls to the real service and reads red (rb-12820). PYTHONPATH would let the
# snapshot's tests import the LIVE tree's modules (rb-11605); PYTEST_ADDOPTS would change the selection and
# the summary format this parses. All three are dropped for the two runs.
_STORAGE_ENV = ("STORAGE_S3_BUCKET", "STORAGE_S3_ENDPOINT_URL", "STORAGE_DDB_SESSIONS_TABLE", "STORAGE_DDB_LOCK_TABLE")
_DROPPED_ENV = _STORAGE_ENV + ("PYTHONPATH", "PYTEST_ADDOPTS")

_COUNT_RES = {k: re.compile(r"(\d+) " + pat) for k, pat in (
    ("passed", "passed"), ("failed", "failed"), ("errors", "errors?"), ("skipped", "skipped"))}
_COUNTED_RE = re.compile(r"\d+ (?:passed|failed|errors?|skipped|deselected|xfailed|xpassed)")
_TIMED_RE = re.compile(r"\bin \d+(?:\.\d+)?s\b")
_NODE_RE = re.compile(r"\S+\.py::\S+")
_SHORT_SUMMARY_RE = re.compile(r"^=+ short test summary info =+$")


def _kill_tree(p):
    """Kill the child AND what it started: a timed-out pytest must not leave its workers running."""
    try:
        if os.name == "posix":
            os.killpg(p.pid, signal.SIGKILL)
        else:
            p.kill()
    except OSError:
        pass


def _run(argv, cwd=None, env=None, timeout=None):
    """-> (rc, stdout, stderr). rc is None when the command never ran to an exit (the third value says why)."""
    kw = {"start_new_session": True} if os.name == "posix" else {}
    try:
        p = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, **kw)
    except OSError as e:
        return None, "", "could not start %s: %s" % (argv[0], e)
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(p)
        p.communicate()
        return None, "", "timed out after %ss and was killed" % timeout
    except BaseException:       # an interrupt (SIGINT, or _interrupted's exit): never leave the tree running
        _kill_tree(p)
        raise
    return p.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace").strip()


def _json_obj(text):
    try:
        d = json.loads(text)
    except ValueError:
        return None
    return d if isinstance(d, dict) else None


def _tail(text, n=3, width=320):
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    s = " / ".join(lines[-n:]) if lines else "no output"
    return s if len(s) <= width else s[:width - 3] + "..."


def _env_int(name, default):
    try:
        v = int(os.environ.get(name, ""))
    except ValueError:
        return default
    return v if v > 0 else default


def _names(items, cap=LIST_CAP):
    items = list(items)
    s = ", ".join(items[:cap])
    return s + (" ... (+%d more)" % (len(items) - cap) if len(items) > cap else "")


def _runner():
    """The scoped runner beside this file, for its referrer check: one definition of "still names" ()."""
    spec = importlib.util.spec_from_file_location("run_scoped_suite", os.path.join(HERE, "run-scoped-suite.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _no_git_env():
    """The environment without GIT_*: an inherited GIT_DIR or GIT_WORK_TREE would point a git call made in a
    snapshot at another repository, and an inherited GIT_INDEX_FILE would write that one's index."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def hermetic_env(snap):
    env = {k: v for k, v in _no_git_env().items() if k not in _DROPPED_ENV}
    # A TMPDIR inside a repository would let a test's git walk up into it from its own temp directory. This stops
    # the walk at the temp dir; the snapshot's own repository is below it and is still found.
    env["GIT_CEILING_DIRECTORIES"] = os.path.dirname(os.path.dirname(os.path.realpath(snap)))
    env["STORAGE_BACKEND"] = "local"        # guard-955: mandatory for any test runner on an own-cloud box
    env["PYTHONUNBUFFERED"] = "1"
    env["PROJECT_ROOT"] = snap              # a script that honours the exported root must read the snapshot
    # pytest cuts each short-summary line to the terminal width and drops the REASON first, so a long node id lost
    # the "contains N failed subtests" wording parse_run keys on; the 2026-12-08 verify ended UNMEASURED again with
    # 13 reds against 11 listed (). Width is a property of the environment, so set it where it is built.
    env["COLUMNS"] = "1000"
    return env


def _extract(tf, dest):
    if hasattr(tarfile, "data_filter"):
        tf.extractall(dest, filter="data")
        return
    for m in tf:                            # a python without the extraction filters: refuse an escaping name
        n = os.path.normpath(m.name)
        if os.path.isabs(n) or n == ".." or n.startswith(".." + os.sep):
            raise ValueError("unsafe archive member %r" % m.name)
        tf.extract(m, dest)


def copy_conf(repo, snap, agent):
    """The agent's local-paths.conf is gitignored, and without it every path-touching test dies at
    resolution (guard-5253) -> (copied, why-not). The daemon port file is NOT copied (rationale)."""
    if not agent:
        return False, "MIND_AGENT is not set"
    try:
        from _paths import agent_dir, PROJECT_ROOT
        rel = os.path.relpath(str(agent_dir(agent)), str(PROJECT_ROOT))
    except Exception as e:  # noqa: BLE001
        return False, "the agent dir did not resolve (%s: %s)" % (type(e).__name__, e)
    src = os.path.join(repo, rel, "local-paths.conf")
    if not os.path.isfile(src):
        return False, "%s does not exist" % src
    dst = os.path.join(snap, rel, "local-paths.conf")
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst)
    except OSError as e:
        return False, "copying %s failed: %s" % (src, e)
    return True, ""


def init_repo(snap):
    """Make an extracted snapshot a repository of its own, one commit of what it holds -> "" or why not.

    Code that proves what a reader takes with git (_composite_layout_guard.py reads the committed blobs) cannot
    run in a bare extract, so the storage writes fell back to whole files: composite tests were red on both arms,
    new ones read as new reds and a looping one ran until the run was killed (g-306-913). Nothing links this
    repository to the one being verified: no remote, no alternates, no worktree. The add and the commit name
    --git-dir, so a failed init cannot fall through to a repository above the snapshot (guard-1276)."""
    snap = os.path.abspath(snap)
    aside = os.path.dirname(snap)                   # the temp root: what is written here is removed with it
    blank, nothing = os.path.join(aside, "git-template"), os.path.join(aside, "git-config")
    try:
        os.makedirs(blank, exist_ok=True)           # an empty template: no hooks and no ignore rules come with it
        with open(nothing, "a", encoding="utf-8"):  # an empty global config: no hooks path, signing or filter here
            pass
    except OSError as e:
        return "could not prepare git for the snapshot: %s" % e
    env = _no_git_env()
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=nothing)
    own = ["git", "--git-dir=" + os.path.join(snap, ".git"), "--work-tree=" + snap]
    steps = (("init", ["git", "init", "--quiet", "--initial-branch=main", "--template=" + blank, snap]),
             ("config", own + ["config", "core.autocrlf", "false"]),
             ("config", own + ["config", "gc.auto", "0"]),     # no background repack of a tree about to be removed
             ("config", own + ["config", "maintenance.auto", "false"]),
             ("add", own + ["add", "--all", "--force"]),       # --force: the tree's ignore rules drop nothing here
             ("commit", own + ["-c", "user.name=drain-verify", "-c", "user.email=drain-verify@localhost",
                               "-c", "commit.gpgsign=false", "-c", "core.hooksPath=" + blank,
                               "commit", "--quiet", "--message", "drain verify snapshot"]))
    for name, argv in steps:
        rc, out, err = _run(argv, cwd=snap, env=env, timeout=SELECT_TIMEOUT_S)
        if rc != 0:
            return "git %s in the snapshot exited %s: %s" % (name, rc, _tail(err or out))
    return ""


def build_snapshot(repo, rev, dest):
    """`git archive` of the code paths of `rev` (a tree id or a commit) into `dest`, then made a repository of
    its own -> "" or why not."""
    rc, out, err = wd.git(repo, "ls-tree", "--name-only", "-z", rev)
    if rc != 0:
        return "git ls-tree %s exited %s: %s" % (rev[:12], rc, err)
    top = {x.decode("utf-8", "replace") for x in out.split(b"\0") if x}
    present = [p for p in CODE_PATHS if p in top]
    if not present:
        return "none of %s exists in %s" % (", ".join(CODE_PATHS), rev[:12])
    os.makedirs(dest, exist_ok=True)
    with tempfile.TemporaryFile() as errf:
        try:
            p = subprocess.Popen(["git", "-C", repo, "archive", "--format=tar", rev, "--", *present],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errf)
        except OSError as e:
            return "could not start git archive: %s" % e
        why = ""
        try:
            with tarfile.open(fileobj=p.stdout, mode="r|") as tf:
                _extract(tf, dest)
            while p.stdout.read(1 << 16):   # tarfile stops at the end-of-archive block and can leave a padding
                pass                        # record unread: closing the pipe on a git still writing is SIGPIPE
        except (tarfile.TarError, OSError, ValueError) as e:
            why = "%s: %s" % (type(e).__name__, e)
        p.stdout.close()
        rc = p.wait()
        errf.seek(0)
        gerr = errf.read().decode("utf-8", "replace").strip()
    if why or rc != 0:
        return "git archive %s exited %s (%s)" % (rev[:12], rc, why or _tail(gerr))
    return init_repo(dest)


def parse_run(text):
    """Read pytest's own account of a run: the counts of its summary line and the id of every red.

    Reds are the `FAILED` / `ERROR` lines of the short summary (`-rfE`) plus `SUBFAILED` lines, which a
    plugin prints for a failed subtest and which a grep for FAILED misses (rb-13159). The two are
    RECONCILED: the lines must account for the summary's failed + errors, or `unreconciled` is set."""
    lines = (text or "").splitlines()
    summary = None
    for line in reversed(lines):
        if _TIMED_RE.search(line) and (_COUNTED_RE.search(line) or "no tests ran" in line):
            summary = line.strip().strip("=").strip()
            break
    counts = {k: 0 for k in _COUNT_RES}
    if summary:
        for k, rx in _COUNT_RES.items():
            m = rx.search(summary)
            counts[k] = int(m.group(1)) if m else 0
    # Ids are read from the short test summary section ONLY. A failed test's captured stdout and log sections
    # come earlier and can hold a line that begins `FAILED ` or `ERROR ` (a logger's ERROR record always does),
    # which would be listed as a red no summary count accounts for. The LAST header is the real one, since a
    # test can print a look-alike; with none, no red is listed and a count of reds stays unreconciled.
    heads = [i for i, line in enumerate(lines) if _SHORT_SUMMARY_RE.match(line)]
    reds, failed_nodes, error_lines, sub_parents, unparsed = [], set(), 0, set(), 0
    for line in (lines[heads[-1] + 1:] if heads else []):
        if line.startswith("FAILED "):
            rid = line.split(" - ", 1)[0].strip()
            reds.append(rid)
            failed_nodes.add(rid.split(" ", 1)[1])
        elif line.startswith("ERROR "):
            reds.append(line.split(" - ", 1)[0].strip())
            error_lines += 1
        elif line.startswith("SUBFAILED"):
            reds.append(line.split(" - ", 1)[0].strip())
            m = _NODE_RE.search(line)
            if m:
                sub_parents.add(m.group(0))
            else:
                unparsed += 1
    listed = len(failed_nodes) + error_lines + len(sub_parents - failed_nodes)
    # A SUBFAILED line can be a red the summary counted on its own. pytest 9's built-in subtests count each one and
    # print the parent as "FAILED node - contains N failed subtests" (a long id cuts that reason away); unittest
    # subTest counts each one and prints NO parent line (pytest 9.1.1: two failing subTests read "2 failed" over two
    # SUBFAILED lines). The older plugin counted the parent once. The lines alone cannot say which one ran ():
    # take the reading the summary confirms, and leave a count neither reading explains unreconciled.
    if sub_parents and len(reds) == counts["failed"] + counts["errors"]:
        listed = len(reds)
    return {"summary": summary, "passed": counts["passed"], "failed": counts["failed"], "errors": counts["errors"],
            "skipped": counts["skipped"], "reds": sorted(set(reds)), "listed": listed,
            "unreconciled": bool(unparsed) or listed != counts["failed"] + counts["errors"]}


def _without_snapshot(text, snap):
    """pytest's output with its own snapshot path replaced by one placeholder. The two arms run from
    <root>/tree and <root>/pre, so a red id that carries the path (a subtest parameter built from
    PROJECT_ROOT does) never matched its twin and a standing red read as new (g-306-856)."""
    spellings = set()
    for r in (snap, os.path.realpath(snap)):
        spellings |= {r, r.replace("\\", "/"), r.replace("\\", "\\\\")}     # as is, turned, repr-doubled
    for s in sorted(spellings, key=len, reverse=True):
        text = text.replace(s, "<snapshot>")
    return text


# pytest keeps 240 characters of a subtest parameter's repr, cutting its middle out, so a long one kept a different part
# of each arm's snapshot path (`tree` and `pre` differ in length) and a red standing on both trees read as new
# (). Every arm starts pytest through this, which turns the cutting off; a pytest without these modules runs
# as it did. The first argument stays the word `pytest`: _under_pytest.sh reads argv for it before a daemon spawn.
_PYTEST_BOOT = """\
import importlib
import os
import sys

sys.path[0] = os.getcwd()          # as `python -m pytest` sets it

from _pytest._io.saferepr import saferepr


def _whole(obj, *args, **kwargs):
    # whole, and with no " - " in it: parse_run ends a red's id at the first one, so a long parameter that holds one
    # would lose its test name now that its middle is kept
    return saferepr(obj, maxsize=10 ** 9).replace(" - ", " -- ")


for name in ("_pytest.subtests", "pytest_subtests.plugin"):
    try:
        module = importlib.import_module(name)
    except ImportError:
        continue
    if hasattr(module, "saferepr"):
        module.saferepr = _whole

import pytest

sys.exit(pytest.main(sys.argv[2:]))
"""


def run_pytest(snap, files, env, timeout):
    """ONE pytest process over `files` from inside `snap` -> the run record (parse_run's fields plus rc)."""
    # addopts is cleared because the repo's own `-q` plus ours makes `-qq`, which prints per-file counts
    # where this parses a summary line (guard-3930); ONE -m, because a second -m silently replaces the first;
    # --color=no because PY_COLORS / FORCE_COLOR colorize without a tty and this parses plain text.
    argv = [sys.executable, "-c", _PYTEST_BOOT, "pytest", "-o", "addopts=", "-p", "no:cacheprovider",
            "-m", "not daemon_integration", "-q", "-rfE", "--color=no", "--continue-on-collection-errors", *files]
    t0 = time.time()
    rc, out, err = _run(argv, cwd=snap, env=env, timeout=timeout)
    run = {"rc": rc, "files": len(files), "elapsed_s": round(time.time() - t0, 1), "err": err}
    if rc is None:
        return run
    run.update(parse_run(_without_snapshot(out, snap)))
    run["tail"] = _tail(out)
    return run


def judge(run):
    """-> (state, code, text): OK (green and non-empty), RED, or UNMEASURED (nothing is proven)."""
    rc = run["rc"]
    if rc is None:
        code = "run-timeout" if "timed out" in run["err"] else "run-unrun"
        return "UNMEASURED", code, "the pytest run did not run to an exit: %s" % run["err"]
    if run.get("summary") is None:
        return "UNMEASURED", "summary-missing", ("pytest exited %s and printed no summary line (%s): nothing is "
                                                 "proven" % (rc, run.get("tail")))
    reds = run["failed"] + run["errors"]
    if rc == 5 or run["passed"] + reds == 0:
        return "UNMEASURED", "zero-tests", ("pytest exited %s with 0 tests run (%s): every selected file collected "
                                            "nothing, or was deselected" % (rc, run["summary"]))
    if rc not in (0, 1):
        return "UNMEASURED", "pytest-aborted", "pytest exited %s (%s): the run did not complete" % (rc, run.get("tail"))
    if rc == 0:
        if reds:
            return "UNMEASURED", "run-inconsistent", "pytest exited 0 but its summary counts %d red(s): %s" % (
                reds, run["summary"])
        if run["passed"] < 1:
            return "UNMEASURED", "zero-passed", "pytest exited 0 with no test passing (%s)" % run["summary"]
        return "OK", "", ""
    if not reds:
        return "UNMEASURED", "run-inconsistent", "pytest exited 1 but its summary counts no red: %s" % run["summary"]
    if run["unreconciled"]:
        return "UNMEASURED", "red-ids-unreconciled", (
            "the summary counts %d red(s) and the short summary accounts for %d (%d id line(s)): which tests are "
            "red is not established" % (reds, run["listed"], len(run["reds"])))
    return "RED", "", ""


def _brief(run):
    if run is None:
        return "not run"
    if run["rc"] is None:
        return "no exit (%s)" % run["err"]
    # The arm's own wall time is the margin against its timeout, so it rides the summary line
    # (: occ552's 2398 s arms were invisible in the text output). A run that recorded no
    # duration shows the summary alone - never "None".
    el = run.get("elapsed_s")
    dur = "" if el is None else " (%s s)" % el
    return "pytest exit %s: %s%s" % (run["rc"], run.get("summary") or "no summary line", dur)


def verify(repo, doc, opts=None):
    """Run every step -> a dict whose `verdict` is CLEAN, STOP or UNMEASURED. The strongest reason decides."""
    opts = opts or SimpleNamespace(max_files=MAX_FILES, timeout=RUN_TIMEOUT_S, keep=False)
    reasons = []
    res = {"verdict": "UNMEASURED", "repo": repo, "pre": None, "tree": None, "head": None, "head_end": None,
           "changed": None, "deleted": None, "blast": None, "runs": {"tree": None, "pre": None}, "new_reds": [],
           "standing_reds": [], "fixed_reds": [], "snapshot": None, "timeout": opts.timeout, "reasons": reasons}

    def add(code, verdict, text):
        reasons.append({"code": code, "verdict": verdict, "text": text})

    def finish():
        res["verdict"] = max((r["verdict"] for r in reasons), key=RANK.get, default="CLEAN")
        return res

    pl = doc.get("planned") if isinstance(doc, dict) else None
    pre = pl.get("pre") if isinstance(pl, dict) else None
    if not (isinstance(pre, str) and OID_RE.match(pre)):
        add("plan-unusable", "UNMEASURED", "the plan file has no usable planned.pre (save one with --drain --save "
            "FILE): there is no tree to verify")
        return finish()
    res["pre"] = pre
    if doc.get("head_moved"):
        add("plan-head-moved", "UNMEASURED", "the plan recorded HEAD moving while it planned, so its HEAD and its "
            "tree are not one snapshot: re-plan")
        return finish()
    tree = pl.get("tree")
    if tree is None:
        add("nothing-planned", "UNMEASURED", "the plan cleared no tip, so it names no tree: there is nothing to verify")
        return finish()
    if not (isinstance(tree, str) and OID_RE.match(tree)):
        add("plan-unusable", "UNMEASURED", "planned.tree is not an object id: nothing was verified")
        return finish()
    head = res["head"] = wd.rev_commit(repo, "HEAD")
    if head is None:
        add("head-unresolved", "UNMEASURED", "HEAD does not resolve in this repository")
        return finish()
    if head != pre:
        add("plan-head-moved", "UNMEASURED", "HEAD is %s and the plan was made on %s: the control and the diff "
            "describe the plan's HEAD, so re-plan" % (head[:12], pre[:12]))
        return finish()
    tree_o = res["tree"] = wd.resolve_tree(repo, tree)
    if tree_o is None:
        add("tree-unresolved", "UNMEASURED", "the planned tree %s does not resolve in this repository (a plan's tree "
            "is an unreferenced object: re-plan if it was collected)" % tree[:12])
        return finish()
    rc, out, err = wd.git(repo, "diff", "--name-status", "-z", "--no-renames", pre, tree_o, "--", *CODE_PATHS)
    toks = [t.decode("utf-8", "replace") for t in out.split(b"\0") if t] if rc == 0 else None
    if toks is None or len(toks) % 2:
        add("diff-unreadable", "UNMEASURED", "could not list the paths the plan changes (git diff exited %s: %s): no "
            "test was chosen" % (rc, err or "odd token count"))
        return finish()
    changed = list(zip(toks[0::2], toks[1::2]))
    if not changed:
        add("nothing-to-verify", "UNMEASURED", "no path of %s differs between the plan's HEAD and the planned tree, "
            "so there is no code to test" % ", ".join(CODE_PATHS))
        return finish()
    tests = sorted(p for s, p in changed if s != "D" and TEST_RE.search(p))
    sources = sorted(p for s, p in changed if not TEST_RE.search(p))
    deleted = sorted(p for s, p in changed if s == "D" and not TEST_RE.search(p))
    res["changed"] = {"paths": len(changed), "tests": len(tests), "sources": len(sources)}

    root = tempfile.mkdtemp(prefix=ROOT_PREFIX)
    res["snapshot"] = {"root": root if opts.keep else None, "kept": bool(opts.keep), "conf_copied": None,
                       "conf_note": "", "mind_data_in_repo": None}
    try:
        _steps(repo, res, add, root, pre, tree_o, tests, sources, deleted, opts)
    finally:
        if not opts.keep:
            _remove_root(root)
    res["head_end"] = wd.rev_commit(repo, "HEAD")
    if res["head_end"] != head:
        add("head-moved", "UNMEASURED", "HEAD moved from %s to %s while the verification ran, so it does not "
            "describe one tree: run it again" % (head[:12], (res["head_end"] or "unresolved")[:12]))
    return finish()


def _writable_then_retry(func, path, _info):
    """rmtree's error hook: git writes its objects read-only, which on Windows stops their removal."""
    try:
        if not os.path.islink(path):
            os.chmod(path, os.stat(path).st_mode | stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def _remove_root(root):
    """Remove the temp root this process created. The name and the parent are checked first: a path that
    is not the mkdtemp result must never reach rmtree (guard-4770)."""
    if (os.path.basename(root).startswith(ROOT_PREFIX)
            and os.path.realpath(os.path.dirname(root)) == os.path.realpath(tempfile.gettempdir())):
        hook = "onexc" if sys.version_info >= (3, 12) else "onerror"
        shutil.rmtree(root, **{hook: _writable_then_retry})


def _steps(repo, res, add, root, pre, tree_o, tests, sources, deleted, opts):
    snap_t = os.path.join(root, "tree")
    why = build_snapshot(repo, tree_o, snap_t)
    if why:
        add("snapshot-failed", "UNMEASURED", "could not build the snapshot of the planned tree: %s" % why)
        return
    copied, note = copy_conf(repo, snap_t, os.environ.get("MIND_AGENT", ""))
    res["snapshot"].update(conf_copied=copied, conf_note=note,
                           mind_data_in_repo=os.path.isdir(os.path.join(repo, ".mind-data")))
    env_t = hermetic_env(snap_t)

    sel = {"selected": [], "unmapped": [], "dropped": [], "corpus": None}
    if sources:
        runner = os.path.join(snap_t, "core", "scripts", "run-scoped-suite.py")
        if not os.path.isfile(runner):
            add("selection-failed", "UNMEASURED", "the planned tree has no core/scripts/run-scoped-suite.py, so the "
                "tests that reach %d changed source path(s) cannot be chosen" % len(sources))
            return
        rc, out, err = _run([sys.executable, runner, "--list-only", "--json", "--changed", *sources], cwd=snap_t,
                            env=env_t, timeout=SELECT_TIMEOUT_S)
        d = _json_obj(out)
        if d is None or not isinstance(d.get("selected"), list):
            add("selection-failed", "UNMEASURED", "the scoped runner's selection did not return a list (exit %s: %s): "
                "no test was chosen for the changed source" % (rc, _tail(err or out)))
            return
        sel = {"selected": d["selected"], "unmapped": list(d.get("unmapped_files") or []),
               "dropped": list(d.get("dropped_inputs") or []), "corpus": d.get("corpus_count")}
    # A deleted source has no content to test: the tests that name it were selected above, and a file of the
    # planned tree that still names it is reported in place of "no test references it" (). Only paths
    # the runner would map (it dropped the rest) are checked.
    gone = [p for p in deleted if p not in sel["dropped"]]
    checked = set()                          # deletions whose referrer check read the tree
    if gone:
        runner = _runner()
        refs, scanned = runner.find_referrers(Path(snap_t), gone)
        res["deleted"] = {"files": gone, "referrers": refs, "scanned": scanned}
        if scanned:
            checked = set(gone)
        else:
            add("referrer-scan-empty", "UNMEASURED", "the plan deletes %d source file(s) and the referrer check "
                "read no file of the planned tree: whether anything still names them is unknown" % len(gone))
        if refs:
            add("deleted-still-referenced", "UNMEASURED", "a deleted file is still named by a file the planned tree "
                "keeps, so the deletion is not verified: %s. Repoint or remove each reference, or read it and "
                "decide it is history" % runner.referrer_text(refs))
    unmapped = [u for u in sel["unmapped"] if u not in checked]
    files = sorted({f.replace(os.sep, "/") for f in sel["selected"]} | set(tests))
    files = [f for f in files if os.path.isfile(os.path.join(snap_t, f))]
    res["blast"] = {"files": len(files), "from_touched_tests": len(tests), "from_selection": len(sel["selected"]),
                    "unmapped": unmapped, "dropped": len(sel["dropped"]), "corpus": sel["corpus"]}
    if not files:
        if sources and set(sources) <= checked:
            return                           # only deletions: the referrer check was their check, nothing to run
        add("nothing-selected", "UNMEASURED", "the plan changes %d source path(s) and no test file reaches any of them, "
            "and it adds or modifies no test: nothing can be run. Unmapped: %s" % (
                len(sources), _names(unmapped or sources)))
        return
    if len(files) > opts.max_files:
        add("blast-too-wide", "UNMEASURED", "%d test files (%s%% of the corpus) are reached, over --max-files %d: a "
            "change this wide wants the full suite, not a blast list" % (
                len(files), round(100.0 * len(files) / sel["corpus"], 1) if sel["corpus"] else "?", opts.max_files))
        return

    run_t = res["runs"]["tree"] = run_pytest(snap_t, files, env_t, opts.timeout)
    state, code, text = judge(run_t)
    if state == "UNMEASURED":
        add(code, "UNMEASURED", "planned tree: " + text)
        return
    if state == "RED":
        _control(repo, res, add, root, pre, files, set(run_t["reds"]), opts)
    if res["blast"]["unmapped"]:
        add("uncovered-changes", "UNMEASURED", "these changed source files are referenced by NO test and were not "
            "verified: %s" % _names(res["blast"]["unmapped"]))
    if state == "RED" and run_t["passed"] == 0:
        add("no-test-passed", "UNMEASURED", "no test passed on the planned tree, so a red that is also red on the "
            "pre-merge tree proves nothing about the merge (an environment that fails every test fails both)")


def _control(repo, res, add, root, pre, files, reds_t, opts):
    """The same list on the pre-merge snapshot -> res.new_reds / standing_reds / fixed_reds and the STOP reasons."""
    def unattributed(why):
        add("reds-unattributed", "STOP", "the planned tree has %d red(s) and the pre-merge control %s, so no red is "
            "attributed: %s" % (len(reds_t), why, _names(sorted(reds_t))))
        res["new_reds"] = sorted(reds_t)

    snap_p = os.path.join(root, "pre")
    why = build_snapshot(repo, pre, snap_p)
    if why:
        return unattributed("could not be built (%s)" % why)
    copy_conf(repo, snap_p, os.environ.get("MIND_AGENT", ""))
    # A file the merge ADDED has no counterpart there: its reds are new by construction.
    files_p = [f for f in files if os.path.isfile(os.path.join(snap_p, f))]
    reds_p = set()
    if files_p:
        run_p = res["runs"]["pre"] = run_pytest(snap_p, files_p, hermetic_env(snap_p), opts.timeout)
        state, code, text = judge(run_p)
        if state == "UNMEASURED":
            return unattributed("could not be measured (%s: %s)" % (code, text))
        reds_p = set(run_p["reds"])
    res["new_reds"] = sorted(reds_t - reds_p)
    res["standing_reds"] = sorted(reds_t & reds_p)
    res["fixed_reds"] = sorted(reds_p - reds_t)
    if res["new_reds"]:
        add("new-reds", "STOP", "%d red(s) on the planned tree are not red on the pre-merge tree (%d standing): %s. "
            "Read what the merge changes there before it is committed; a red may still be a snapshot artifact, so "
            "run it once in the live tree (rb-13235)" % (len(res["new_reds"]), len(res["standing_reds"]),
                                                          _names(res["new_reds"])))


def render(res):
    n, b = res["changed"], res["blast"]
    out = ["drain verify (READ-ONLY): plan HEAD %s, planned tree %s, %s changed path(s) (%s source, %s test), "
           "blast list %s file(s)" % (
               (res["pre"] or "unresolved")[:12], (res["tree"] or "unresolved")[:12],
               "?" if n is None else n["paths"], "?" if n is None else n["sources"], "?" if n is None else n["tests"],
               "?" if b is None else b["files"])]
    # Each arm's duration against the per-run timeout, so the margin that a timeout would have cut
    # is visible on the text output too, not only in the JSON (). `timeout` is a scalar on res
    # so the result stays JSON-serializable (a SimpleNamespace here broke `--json`).
    timeout = res.get("timeout")
    for label, key in (("planned tree", "tree"), ("pre-merge control", "pre")):
        run = res["runs"][key]
        el = run.get("elapsed_s") if run else None
        margin = ""
        if timeout and el is not None:
            margin = " (timeout %s s, margin %s s)" % (timeout, round(timeout - el, 1))
        out.append("  %s: %s%s" % (label, _brief(run), margin))
    s = res["snapshot"]
    if s and s["conf_copied"] is False:
        out.append("  local-paths.conf was not copied into the snapshot (%s): path-touching tests may read red on "
                   "both trees" % s["conf_note"])
    if s and s["mind_data_in_repo"]:
        out.append("  the repository has a .mind-data/ storage root that the snapshot does not carry: tests that read "
                   "the world or meta resolve differently there and may read red on both trees (guard-5253)")
    if s and s["kept"]:
        out.append("  snapshots kept under %s" % s["root"])
    d = res.get("deleted")
    if d:
        out.append("  %d deleted source file(s) checked for referrers in place of a test (%d file(s) read): %s" % (
            len(d["files"]), d["scanned"], _names(d["files"])))
    for r in res["reasons"]:
        out.append("  - %s: %s" % (r["code"], r["text"]))
    t = res["runs"]["tree"]
    out.append("drain verify: %s | tested tree %s | %s test(s) passed on the planned tree | new reds %d | standing "
               "reds %d | fixed %d | HEAD %s" % (
                   res["verdict"], res["tree"] or "unresolved",
                   t["passed"] if t and t.get("summary") else "?", len(res["new_reds"]), len(res["standing_reds"]),
                   len(res["fixed_reds"]), (res["head"] or "unresolved")[:12]))
    return out


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        print("drain verify REFUSED: %s; nothing was run" % message, file=sys.stderr)
        raise SystemExit(RC_FAULT)


def _main(argv):
    ap = _Parser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--keep", action="store_true", help="leave the two snapshots on disk (and print where)")
    ap.add_argument("--max-files", type=int, default=_env_int("WORKER_REF_VERIFY_MAX_FILES", MAX_FILES))
    ap.add_argument("--timeout", type=int, default=_env_int("WORKER_REF_VERIFY_TIMEOUT_S", RUN_TIMEOUT_S))
    args = ap.parse_args(argv)
    if args.max_files < 1 or args.timeout < 1:
        ap.error("--max-files and --timeout must be positive")
    try:
        with open(args.plan, "rb") as f:
            saved = json.loads(f.read().decode("utf-8"))
    except (OSError, ValueError) as e:
        print("drain verify REFUSED: the plan file did not parse (%s); nothing was run" % e, file=sys.stderr)
        return RC_FAULT
    res = verify(args.repo, saved, args)
    print(json.dumps(res, sort_keys=True) if args.json else "\n".join(render(res)))
    return VERDICT_RC[res["verdict"]]


def main(argv=None):
    try:
        return _main(argv)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        print("drain verify FAULT: an internal error, NOT a verdict (%s: %s)" % (type(e).__name__, e), file=sys.stderr)
        return RC_FAULT


def _interrupted(signum, frame):
    """SIGINT / SIGTERM / SIGHUP: unwind through the `finally` blocks, so the pytest tree is killed and the
    snapshot removed, and exit as a fault. Killing this process outright, as a background-task limit does,
    skips all of that: the signals are caught here so that a polite stop is cleaned up."""
    print("drain verify INTERRUPTED by %s: nothing was verified, so this is a fault and never a verdict" %
          signal.Signals(signum).name, file=sys.stderr)
    sys.exit(RC_FAULT)


if __name__ == "__main__":
    for _name in ("SIGINT", "SIGTERM", "SIGHUP"):      # SIGHUP does not exist on every platform
        if hasattr(signal, _name):
            signal.signal(getattr(signal, _name), _interrupted)
    sys.exit(main())
