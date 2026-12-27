#!/usr/bin/env python3
"""The post-merge checks of the one-invocation carrier drain (, unit c).

After the planned merges are committed, this runs the checks the g-306-284 protocol runs by hand, runs ALL
of them, and prints one verdict with every reason listed:

  record audit   merge_record_audit.py <pre>: did the merges lose or regress a record in a ledger?
  scoped suite   run-scoped-suite.sh --since <pre>: the tests that reference a module the merges changed, and
                 for a deleted one, the files that still name it
  touched tests  the test files the merges added or modified, run explicitly: the scoped runner maps from
                 changed SOURCE files, so a test file nothing else changed is selected by nothing
  domain leak    domain-leak-check.sh: no domain terms in the framework files
  served head    does the daemon serve code that is current for HEAD? Asked only when its code surface
                 changed since <pre>, and last, so a recycle the earlier checks armed can land first

<pre> is `planned.pre` of a plan saved with `worker_ref_drain.py plan --save FILE`: the HEAD the plan was made
on. Nothing else in the plan is read. Whether the planned tips LANDED is the landing check's question.

CLI:  worker_ref_drain_post.py --repo R --plan FILE [--json]

Verdicts, in the family of the landing check (the strongest reason decides):
  CLEAN        exit 0  every check ran and found nothing
  STOP         exit 1  a check found something a reader must decide about
  UNMEASURED   exit 2  a check could not run or could not read, or HEAD moved under the run: nothing proven
  no verdict   exit 4  a refusal or an internal fault. NEVER a verdict (guard-5093): read the message
Exit 0 is the only code that lets the drain go on. An import-time crash exits 1 with a traceback and no
`drain post-merge:` line, so a caller reads the line, not only the code.

It writes no repository file and merges, pushes, retires and recycles nothing. The tools it runs keep their
own side effects, exactly as when run by hand: the scoped suite writes its log under the temp dir and the
leak check logs its gate firing.

Every tool's exit code is read together with evidence the tool really looked (guard-5126, guard-5430): a
clean audit must name a clean store, a clean leak check must print its CLEAN line, an exit 1 from the leak
check must carry its leak footer. Without that evidence the check is UNMEASURED, never CLEAN and never STOP.

TEST-ONLY seams (the env is never set in production and a test pins each default): WORKER_REF_POST_AUDIT_PY,
WORKER_REF_POST_SUITE_SH, WORKER_REF_POST_LEAK_SH, WORKER_REF_POST_SURFACE_SH, WORKER_REF_POST_HEALTH_CMD,
WORKER_REF_POST_SERVED_WAIT_S, WORKER_REF_POST_SERVED_INTERVAL_S.

Rationale (WHY each tool is read with coverage evidence, why every check runs, why served head is last):
core/config/rationale/worker-ref-drain-post-merge.md
"""
import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

from _runtime_bash import BASH, bash_cmd  # guard-580: never a bare "bash" argv[0]

HERE = os.path.dirname(os.path.abspath(__file__))
OID_RE = re.compile(r"^[0-9a-f]{40}$")
TEST_RE = re.compile(r"(^|/)(test_[^/]+|[^/]+_test)\.py$")     # pytest's own default python_files
RANK = {"CLEAN": 0, "UNMEASURED": 1, "STOP": 2}
VERDICT_RC = {"CLEAN": 0, "STOP": 1, "UNMEASURED": 2}
RC_FAULT = 4

AUDIT_TIMEOUT_S = 600
SUITE_TIMEOUT_S = 2100      # the scoped runner bounds its own pytest at 1800: this must outlast it
COLLECT_TIMEOUT_S = 300
TESTS_TIMEOUT_S = 1800
LEAK_TIMEOUT_S = 600
SURFACE_TIMEOUT_S = 60
HEALTH_TIMEOUT_S = 15
SERVED_WAIT_S = 30.0        # the post-merge hook recycles detached: kill, respawn, up to 10 s readiness
SERVED_INTERVAL_S = 3.0
SERVED_MIN_PROBES = 2       # guard-2264: one read is not a verdict in a rollout window

# A moto test does not intercept a custom endpoint, so a reducer shell that carries these names sends
# fake-credential calls to the real service and reads red (rb-12820). Dropped for the two test runs only.
_STORAGE_ENV = ("STORAGE_S3_BUCKET", "STORAGE_S3_ENDPOINT_URL", "STORAGE_DDB_SESSIONS_TABLE", "STORAGE_DDB_LOCK_TABLE")

# The canonical daemon health read: the runtime helper's own URL and auth, never a re-derived port.
_HEALTH_SH = (
    '. "$1/core/scripts/_runtime.sh" >/dev/null 2>&1 || exit 4\n'
    'base="$(rt_base_url)"\n'
    '[ -n "$base" ] || exit 5\n'
    '_rt_health_curl -s -f --max-time 5 "$base/v1/admin/health"\n')

_SUITE_RC = {"PASS": 0, "PASS_WITH_SKIPS": 0, "FAIL": 1, "INCONCLUSIVE": 2, "PASS_WITH_GAPS": 2}


def _tool(env_name, default_name):
    return os.environ.get(env_name) or os.path.join(HERE, default_name)


def _kill_tree(p):
    """Kill the child AND what it started: a timed-out wrapper must not leave its pytest running."""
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
    return p.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace").strip()


def git(repo, *args):
    return _run(["git", "-C", repo, *args])


def rev_commit(repo, name):
    rc, out, _ = git(repo, "rev-parse", "--verify", "--quiet", name + "^{commit}")
    return out.strip() if rc == 0 and OID_RE.match(out.strip()) else None


def is_ancestor(repo, sha, ref):
    rc, _, _ = git(repo, "merge-base", "--is-ancestor", sha, ref)
    return True if rc == 0 else False if rc == 1 else None


def count_range(repo, rng):
    rc, out, _ = git(repo, "rev-list", "--count", rng)
    return int(out.strip()) if rc == 0 and out.strip().isdigit() else None


def _int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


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


def _r(code, verdict, text):
    return {"code": code, "verdict": verdict, "text": text}


def _done(name, reasons, detail, na=False, **facts):
    status = "N/A" if na else max((r["verdict"] for r in reasons), key=RANK.get, default="CLEAN")
    return {"name": name, "status": status, "detail": detail, "reasons": reasons, "facts": facts}


def hermetic_env():
    env = {k: v for k, v in os.environ.items() if k not in _STORAGE_ENV}
    env["STORAGE_BACKEND"] = "local"        # guard-955: mandatory for any test runner on an own-cloud box
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _loss_line(s):
    bits = []
    if _int(s.get("alarm_count")):
        ids = ", ".join(str(a.get("id")) for a in (s.get("alarm_ids") or [])[:3] if isinstance(a, dict))
        bits.append("%d non-terminal record(s) unreachable (%s)" % (_int(s.get("alarm_count")), ids))
    if s.get("lost_rows"):
        bits.append("%s row(s) lost" % s.get("lost_rows"))
    if _int(s.get("regression_count")) or s.get("regressions"):
        bits.append("%d regression(s), first: %s" % (_int(s.get("regression_count"), len(s.get("regressions") or [])),
                                                      (s.get("regressions") or ["?"])[0]))
    return "%s (%s): %s" % (s.get("path"), s.get("handler"), "; ".join(bits) or s.get("reason") or "no detail")


def landed_merge(ctx):
    """The first commit on HEAD's first-parent line between pre and HEAD whose tree is the plan's planned tree: the
    commit the drain's own merges produced (g-306-729). None when the plan names no tree or no commit carries it
    (the merges landed other than as planned), and the audit then reads the working tree as before."""
    tree = getattr(ctx, "planned_tree", None)
    if not (isinstance(tree, str) and OID_RE.match(tree)):
        return None
    rc, out, _ = git(ctx.repo, "rev-list", "--first-parent", "--reverse", "%s..%s" % (ctx.pre, ctx.head))
    if rc != 0:
        return None
    for sha in out.split():
        rc, t, _ = git(ctx.repo, "rev-parse", "--verify", "--quiet", sha + "^{tree}")
        if rc == 0 and t.strip() == tree and OID_RE.match(sha):
            return sha
    return None


def check_record_audit(ctx):
    name = "record audit"
    audit = _tool("WORKER_REF_POST_AUDIT_PY", "merge_record_audit.py")
    if not os.path.isfile(audit):
        return _done(name, [_r("audit-missing", "UNMEASURED",
                               "the record audit %s does not exist: no ledger was compared" % audit)], "not run")
    # The audit's default post state is the working tree, which also holds every commit integrated after the
    # drain's merges (an owner extending its own day row): that reads as LOSS. Compare with the commit the merges
    # produced when the plan lets us find it ().
    merged = landed_merge(ctx)
    argv = [sys.executable, audit, ctx.pre, "--json"] + (["--post", merged] if merged else [])
    rc, out, err = _run(argv, cwd=ctx.repo, timeout=AUDIT_TIMEOUT_S)
    if rc is None:
        return _done(name, [_r("audit-unrun", "UNMEASURED", "the record audit did not run to an exit: %s" % err)],
                     "not run")
    payload = _json_obj(out) or {}
    scope, stores = payload.get("scope"), payload.get("stores")
    if rc not in (0, 1) or not isinstance(scope, dict) or not isinstance(stores, list):
        return _done(name, [_r("audit-unreadable", "UNMEASURED",
                               "the record audit exited %s and printed no readable report (%s): nothing was "
                               "compared" % (rc, _tail(err or out)))], "unreadable")
    losses = [s for s in stores if isinstance(s, dict) and s.get("verdict") == "LOSS"]
    clean = _int(scope.get("clean"))
    detail = "%s store file(s) audited: %d clean, %s skipped (absent at pre), %s not audited (non-JSONL), %s loss; %s" % (
        scope.get("audited"), clean, scope.get("skipped_absent_at_pre"), scope.get("not_audited_non_jsonl"),
        scope.get("loss"), ("against the drain's landed merge %s" % merged[:12]) if merged else
        "against the working tree (no commit in the range carries the planned tree)")
    reasons = []
    if rc == 1 or losses or _int(scope.get("loss")) > 0:
        reasons.append(_r("record-loss", "STOP",
                          "the audit (exit %d) reports LOSS in %d store(s): %s. It has known false positives on a "
                          "designed renumber (g-115-11235), so READ the rows (`py -3 core/scripts/"
                          "merge_record_audit.py %s`) before restoring or accepting them"
                          % (rc, len(losses), "; ".join(_loss_line(s) for s in losses[:5]) or "none named",
                             ctx.pre[:12])))
    elif clean < 1:
        reasons.append(_r("audit-empty-scope", "UNMEASURED",
                          "the audit exited 0 but found no clean store file (%s): nothing was proven, and a clean "
                          "exit without a clean store means it did not read (guard-5126)" % detail))
    return _done(name, reasons, detail, audited=scope.get("audited"), clean=clean, loss=scope.get("loss"))


def check_scoped_suite(ctx):
    name = "scoped suite"
    suite = _tool("WORKER_REF_POST_SUITE_SH", "run-scoped-suite.sh")
    if not os.path.isfile(suite):
        return _done(name, [_r("suite-missing", "UNMEASURED",
                               "the scoped runner %s does not exist: no test ran" % suite)], "not run")
    rc, out, err = _run(bash_cmd(suite, "--since", ctx.pre, "--json"), cwd=ctx.repo, env=ctx.env,
                        timeout=SUITE_TIMEOUT_S)
    if rc is None:
        return _done(name, [_r("suite-unrun", "UNMEASURED", "the scoped suite did not run to an exit: %s" % err)],
                     "not run")
    d = _json_obj(out)
    verdict = d.get("verdict") if d else None
    if rc not in (0, 1, 2) or d is None or verdict not in _SUITE_RC:
        return _done(name, [_r("suite-unreadable", "UNMEASURED",
                               "the scoped suite exited %s and printed no readable verdict (%s): no test is "
                               "proven" % (rc, _tail(err or out)))], "unreadable")
    detail = "%s: %s of %s test files selected (%s%% of corpus), %ss" % (
        verdict, d.get("selected_count"), d.get("corpus_count"), d.get("selected_share_pct"), d.get("elapsed_s"))
    facts = {"verdict": verdict, "selected": d.get("selected_count"), "corpus": d.get("corpus_count"),
             "log": d.get("log")}
    if _SUITE_RC[verdict] != rc:
        return _done(name, [_r("suite-verdict-mismatch", "UNMEASURED",
                               "the scoped suite exited %d but its report says %s (which exits %d): the two "
                               "disagree, so neither is trusted" % (rc, verdict, _SUITE_RC[verdict]))], detail, **facts)
    reasons = []
    refs = d.get("deleted_referrers")
    if refs:
        # A deletion is checked for files that still name it instead of being tested ().
        reasons.append(_r("suite-deleted-referenced", "UNMEASURED",
                          "deleted file(s) are still named by files the repository keeps, so the deletion is not "
                          "verified: %s. Repoint or remove each reference, or read it and decide it is history"
                          % "; ".join("%s <- %s" % (k, ", ".join(v[:6])) for k, v in refs.items())))
    if verdict == "FAIL":
        reasons.append(_r("suite-red", "STOP",
                          "the scoped suite FAILED (%s). Re-run `bash core/scripts/run-scoped-suite.sh --since %s "
                          "--triage` to label each red as pre-existing, owned or outside the change: a red may not "
                          "be this merge's (rb-10266)" % (d.get("reason"), ctx.pre[:12])))
    elif verdict == "INCONCLUSIVE":
        reasons.append(_r("suite-inconclusive", "UNMEASURED", "the scoped suite is INCONCLUSIVE: %s" % d.get("reason")))
    elif verdict == "PASS_WITH_GAPS" and (d.get("unmapped_files") or not refs):
        reasons.append(_r("suite-gaps", "UNMEASURED",
                          "the scoped suite passed what it selected, but these changed files are referenced by NO "
                          "test and were not verified: %s" % ", ".join(d.get("unmapped_files") or ["?"])))
    elif verdict == "PASS_WITH_SKIPS":
        detail += " (QUALIFIED over %d file(s) skipped at module level: %s)" % (
            len(d.get("skipped_module_files") or []), ", ".join(d.get("skipped_module_files") or []))
    return _done(name, reasons, detail, **facts)


def check_touched_tests(ctx):
    name = "touched tests"
    rc, out, err = git(ctx.repo, "diff", "--name-only", "--diff-filter=AM", "-z", ctx.pre, ctx.head)
    if rc != 0:
        return _done(name, [_r("tests-unlisted", "UNMEASURED",
                               "could not list the files the merges touched (git diff exited %s: %s): no test was "
                               "chosen" % (rc, _tail(err)))], "not run")
    files = sorted(p for p in out.split("\0") if p and TEST_RE.search(p))
    if not files:
        return _done(name, [], "no test file was added or modified in the range", na=True)
    # addopts is cleared because the repo's own `-q` plus ours makes `-qq`, which prints per-file counts
    # where this parses node ids and drops the passed count (guard-3930, rb-12311).
    base = [sys.executable, "-m", "pytest", "-o", "addopts=", "-p", "no:cacheprovider", "-m", "not daemon_integration"]
    rc, out, err = _run(base + ["--collect-only", "-q", *files], cwd=ctx.repo, env=ctx.env, timeout=COLLECT_TIMEOUT_S)
    if rc is None or rc not in (0, 5):
        return _done(name, [_r("tests-uncollected", "UNMEASURED",
                               "collecting the %d touched test file(s) failed (pytest exit %s: %s): none ran"
                               % (len(files), rc, _tail(err or out)))], "not run")
    collected = {l.split("::", 1)[0] for l in out.splitlines() if "::" in l}
    zero = [f for f in files if f not in collected]
    run_files = [f for f in files if f in collected]
    reasons = []
    if zero:
        reasons.append(_r("tests-zero-collected", "UNMEASURED",
                          "%d touched test file(s) collect no test (a main()-style file, or every test is deselected "
                          "by -m 'not daemon_integration'), so nothing ran for them: %s. Run them by hand: `bash "
                          "core/scripts/tests/run-invisible-suites.sh --files %s`" % (len(zero), ", ".join(zero),
                                                                                      " ".join(zero))))
    if not run_files:
        return _done(name, reasons, "0 of %d touched test file(s) collect a test" % len(files), touched=len(files))
    rc, out, err = _run(base + ["-q", "-rfE", *run_files], cwd=ctx.repo, env=ctx.env, timeout=TESTS_TIMEOUT_S)
    if rc is None:
        reasons.append(_r("tests-unrun", "UNMEASURED", "the touched tests did not run to an exit: %s" % err))
        return _done(name, reasons, "not run", touched=len(files))
    m = re.search(r"(\d+) passed", out)
    passed = int(m.group(1)) if m else 0
    detail = "%d of %d touched test file(s) ran, %d passed" % (len(run_files), len(files), passed)
    if rc == 1:
        failed = [l.strip() for l in out.splitlines() if l.startswith(("FAILED ", "ERROR "))]
        reasons.append(_r("tests-red", "STOP",
                          "%d touched test(s) failed or errored: %s. A merged test may not be the merge's: prove "
                          "ownership with a pre-merge control before reverting (rb-10266)"
                          % (len(failed), "; ".join(failed[:8]) or _tail(out))))
    elif rc != 0 or passed < 1:
        reasons.append(_r("tests-aborted", "UNMEASURED",
                          "pytest exited %s and counted %d passed over %d collected file(s) (%s): the touched tests "
                          "are not proven" % (rc, passed, len(run_files), _tail(err or out))))
    return _done(name, reasons, detail, touched=len(files), ran=len(run_files), passed=passed)


def check_domain_leak(ctx):
    name = "domain leak"
    leak = _tool("WORKER_REF_POST_LEAK_SH", "domain-leak-check.sh")
    if not os.path.isfile(leak):
        return _done(name, [_r("leak-check-missing", "UNMEASURED",
                               "the leak check %s does not exist: no file was scanned" % leak)], "not run")
    rc, out, err = _run(bash_cmd(leak), cwd=ctx.repo, timeout=LEAK_TIMEOUT_S)
    if rc is None:
        return _done(name, [_r("leak-check-unrun", "UNMEASURED", "the leak check did not run to an exit: %s" % err)],
                     "not run")
    lines = [l for l in out.splitlines() if l.strip()]
    scope = next((l.strip().rstrip(":") for l in lines if l.startswith("SCOPE:")), "no SCOPE line")
    if rc == 0 and any(l.startswith("CLEAN:") for l in lines):
        return _done(name, [], scope)
    if rc == 1 and any(l.startswith("Run with --verbose") for l in lines):
        unscoped = " The seed include-set did not resolve and the scan ran UNSCOPED, so a hit may be a file the " \
                   "seed never ships (rb-13254)." if "scanning UNSCOPED" in out + err else ""
        hits = [l.strip() for l in lines if l.strip() and not l.startswith(("SCOPE:", "Run with --verbose"))]
        return _done(name, [_r("domain-leak", "STOP", "the leak check found domain terms: %s.%s Run `bash core/scripts/"
                               "domain-leak-check.sh --verbose` for the lines" % ("; ".join(hits[:8]), unscoped))],
                     scope)
    return _done(name, [_r("leak-check-unverdicted", "UNMEASURED",
                           "the leak check exited %s without its %s line (%s): an aborted run, not a verdict. It "
                           "runs under set -e, so exit 1 alone is not a leak finding"
                           % (rc, "CLEAN" if rc == 0 else "leak footer", _tail(err or out)))], scope)


def _read_served(repo):
    """-> (sha or None, why not)."""
    cmd = os.environ.get("WORKER_REF_POST_HEALTH_CMD")
    argv = [BASH, "-c", cmd] if cmd else [BASH, "-c", _HEALTH_SH, "_", repo]
    rc, out, err = _run(argv, cwd=repo, timeout=HEALTH_TIMEOUT_S)
    if rc is None:
        return None, err
    d = _json_obj(out)
    sha = d.get("git_head_sha") if d else None
    if isinstance(sha, str) and OID_RE.match(sha):
        return sha, ""
    if rc != 0:
        return None, "the health read exited %s (%s)" % (rc, _tail(err or out))
    return None, "the health reply has no usable git_head_sha (%s)" % _tail(out)


def _served_state(ctx, surface):
    """-> (state, sha, why): fresh = serves HEAD or code that is current for it; stale = serves older code."""
    sha, why = _read_served(ctx.repo)
    if sha is None:
        return "unreadable", None, why
    if sha == ctx.head:
        return "fresh", sha, ""
    rc, _, err = _run(bash_cmd(surface, sha), cwd=ctx.repo, timeout=SURFACE_TIMEOUT_S)
    if rc == 1:
        return "fresh", sha, "the daemon code surface is unchanged since %s" % sha[:12]
    if rc == 0:
        return "stale", sha, ""
    return "unreadable", sha, "the surface predicate exited %s (%s)" % (rc, _tail(err))


def check_served_head(ctx):
    name = "served head"
    surface = _tool("WORKER_REF_POST_SURFACE_SH", "mind-api-code-changed.sh")
    if not os.path.isfile(surface):
        return _done(name, [_r("surface-missing", "UNMEASURED",
                               "the daemon-surface predicate %s does not exist: whether the daemon needed a recycle "
                               "is unknown" % surface)], "not run")
    rc, _, err = _run(bash_cmd(surface, ctx.pre), cwd=ctx.repo, timeout=SURFACE_TIMEOUT_S)
    if rc == 1:
        return _done(name, [], "the daemon code surface is unchanged since %s; the daemon was not asked" % ctx.pre[:12],
                     na=True)
    if rc != 0:
        return _done(name, [_r("surface-unmeasured", "UNMEASURED",
                               "the daemon-surface predicate exited %s (%s): whether the daemon needed a recycle is "
                               "unknown" % (rc, _tail(err)))], "not run")
    wait = float(os.environ.get("WORKER_REF_POST_SERVED_WAIT_S", SERVED_WAIT_S))
    interval = float(os.environ.get("WORKER_REF_POST_SERVED_INTERVAL_S", SERVED_INTERVAL_S))
    start, reads = time.monotonic(), []
    while True:
        reads.append(_served_state(ctx, surface))
        states = [r[0] for r in reads]
        if len(states) >= SERVED_MIN_PROBES and states[-1] == states[-2] == "fresh":
            break
        if len(states) >= SERVED_MIN_PROBES and time.monotonic() - start >= wait:
            break
        if interval > 0:
            time.sleep(interval)
    states = [r[0] for r in reads]
    seq = " ".join(states)
    last_sha = next((r[1] for r in reversed(reads) if r[1]), None)
    why = next((r[2] for r in reversed(reads) if r[2] and r[0] == "unreadable"), "")
    elapsed = time.monotonic() - start
    detail = "%d read(s) over %.0fs: %s" % (len(reads), elapsed, seq)
    reasons = []
    if states[-2:] == ["fresh", "fresh"]:
        pass
    elif all(s == "stale" for s in states):
        reasons.append(_r("daemon-stale", "STOP",
                          "the daemon serves %s while HEAD is %s and its loaded code differs between them (the "
                          "surface predicate exits 0 for the served sha). Observed on %s. The post-merge hook runs "
                          "`mind-api-start.sh --restart` detached; whether it ran, was refused by the 60 s minimum "
                          "interval or failed is not established here (rb-7302). `bash core/scripts/mind-api-start.sh "
                          "--restart` recycles it" % ((last_sha or "?")[:12], ctx.head[:12], detail)))
    elif all(s == "unreadable" for s in states):
        reasons.append(_r("served-head-unreadable", "UNMEASURED",
                          "the daemon's served head could not be read on any of %d attempt(s): %s" % (len(reads), why)))
    else:
        reasons.append(_r("served-head-unstable", "UNMEASURED",
                          "the daemon's served head did not settle on two consecutive fresh reads (%s): a single read "
                          "is no verdict in a rollout window (guard-2264)" % seq))
    return _done(name, reasons, detail, served=last_sha, reads=len(reads))


CHECKS = (check_record_audit, check_scoped_suite, check_touched_tests, check_domain_leak, check_served_head)


def post(repo, doc):
    """Run every check -> a dict whose `verdict` is CLEAN, STOP or UNMEASURED. The strongest reason decides."""
    reasons = []
    res = {"verdict": "UNMEASURED", "repo": repo, "pre": None, "head": None, "head_end": None, "commits": None,
           "checks": [], "reasons": reasons}

    def finish():
        res["verdict"] = max((r["verdict"] for r in reasons), key=RANK.get, default="CLEAN")
        return res

    pl = doc.get("planned") if isinstance(doc, dict) else None
    pre = pl.get("pre") if isinstance(pl, dict) else None
    if not (isinstance(pre, str) and OID_RE.match(pre)):
        reasons.append(_r("plan-unusable", "UNMEASURED", "the plan file has no usable planned.pre (save one with "
                          "--drain --save FILE): there is no range to check"))
        return finish()
    res["pre"] = pre
    head = res["head"] = rev_commit(repo, "HEAD")
    if head is None:
        reasons.append(_r("head-unresolved", "UNMEASURED", "HEAD does not resolve in this repository"))
        return finish()
    anc = is_ancestor(repo, pre, head)
    if anc is False:
        reasons.append(_r("pre-not-ancestor", "STOP", "the plan's HEAD %s is not an ancestor of HEAD now (%s): HEAD was "
                          "reset or moved onto another line since the plan, so there is no range to check"
                          % (pre[:12], head[:12])))
        return finish()
    if anc is None:
        reasons.append(_r("pre-unreadable", "UNMEASURED", "could not tell whether the plan's HEAD %s is an ancestor of "
                          "HEAD" % pre[:12]))
        return finish()
    res["commits"] = count_range(repo, "%s..%s" % (pre, head))
    if pre == head:
        reasons.append(_r("nothing-merged", "UNMEASURED", "HEAD equals the plan's HEAD %s: nothing landed since the "
                          "plan, so no post-merge check ran" % pre[:12]))
        return finish()
    ctx = SimpleNamespace(repo=repo, pre=pre, head=head, env=hermetic_env(), planned_tree=pl.get("tree"))
    for check in CHECKS:
        try:
            c = check(ctx)
        except Exception as e:  # noqa: BLE001  a bug in one check must not discard the others' results
            c = _done(check.__name__.replace("check_", "").replace("_", " "),
                      [_r("check-fault", "UNMEASURED", "internal fault in %s, NOT a measurement: %s: %s"
                          % (check.__name__, type(e).__name__, e))], "faulted")
        for r in c.pop("reasons"):
            r["check"] = c["name"]
            reasons.append(r)
        res["checks"].append(c)
    res["head_end"] = rev_commit(repo, "HEAD")
    if res["head_end"] != head:
        reasons.append(_r("head-moved", "UNMEASURED", "HEAD moved from %s to %s while the checks ran, so their verdicts "
                          "do not describe one tree: run them again" % (head[:12], (res["head_end"] or "unresolved")[:12])))
    return finish()


def render(res):
    n = res["commits"]
    out = ["drain post-merge checks: plan HEAD %s -> HEAD %s, %s commit(s)" % (
        (res["pre"] or "unresolved")[:12], (res["head"] or "unresolved")[:12], "?" if n is None else n)]
    for i, c in enumerate(res["checks"], 1):
        out.append("  [%d/%d] %s: %s - %s" % (i, len(res["checks"]), c["name"], c["status"], c["detail"]))
    for r in res["reasons"]:
        out.append("  - %s: %s" % (r["code"], r["text"]))
    out.append("drain post-merge: %s | %s | HEAD %s" % (
        res["verdict"], " | ".join("%s %s" % (c["name"], c["status"]) for c in res["checks"]) or "no check ran",
        (res["head"] or "unresolved")[:12]))
    return out


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        print("drain post-merge REFUSED: %s; nothing was checked" % message, file=sys.stderr)
        raise SystemExit(RC_FAULT)


def _main(argv):
    ap = _Parser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        with open(args.plan, "rb") as f:
            saved = json.loads(f.read().decode("utf-8"))
    except (OSError, ValueError) as e:
        print("drain post-merge REFUSED: the plan file did not parse (%s); nothing was checked" % e, file=sys.stderr)
        return RC_FAULT
    res = post(args.repo, saved)
    print(json.dumps(res, sort_keys=True) if args.json else "\n".join(render(res)))
    return VERDICT_RC[res["verdict"]]


def main(argv=None):
    try:
        return _main(argv)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        print("drain post-merge FAULT: an internal error, NOT a verdict (%s: %s)" % (type(e).__name__, e),
              file=sys.stderr)
        return RC_FAULT


if __name__ == "__main__":
    sys.exit(main())
