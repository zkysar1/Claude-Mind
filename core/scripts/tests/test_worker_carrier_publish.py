""" -- a worker close publishes the commits only git can carry.

The worker close RECORDED that worker-loop Phase 3.8 had pushed HEAD to the carrier ref, and that
step is one the model has to remember: measured 2026-11-28 on 11 worker Bodies over 7 days, 48
carrier pushes against 275 closes, and all 3 of their own commits that changed a path outside
agents/ on no remote ref. `iteration-push.sh --publish-worker`, run by iteration-close.sh's
do_verify on every worker close, pushes HEAD to refs/workers/<agent>/<sid> when such a commit is
unpublished. It never fetches, merges, moves HEAD or pushes the shared branch.

Every "published nothing" assertion carries a positive control on the same fixture with the
refusing condition removed (guard-4166), so none can pass on a fixture that could never publish.
The last tests pin the do_verify wiring structurally, the way
test_iteration_close_worker_deploy_sweep.py pins its sweep: do_verify writes goal status and the
stores and cannot run hermetically for what this assertion is worth.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
for _p in (str(CORE_SCRIPTS), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _bash_helpers import BASH  # noqa: E402
from test_iteration_push_tick_age_floor import (  # noqa: E402
    PUSH_SH, _commit_file, _env, _git, _merges, _must, _origin_main, _out, _pair, _probe, _tip,
)

ICLOSE = CORE_SCRIPTS / "iteration-close.sh"
AGENT = "alpha"
SID = "9f8e7d6c5b4a39281706f5e4d3c2b1a0"
REF = f"refs/workers/{AGENT}/{SID}"
MARKER = "iteration-push-worker-published"


def _carrier(origin):
    r = _git(origin, "rev-parse", "--verify", "-q", REF)
    return r.stdout.strip() if r.returncode == 0 else ""


def _publish(repo, *extra, env_extra=None):
    return subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(repo), "--publish-worker", "--strict",
         "--worker-ref-agent", AGENT, "--worker-ref-sid", SID, *extra],
        capture_output=True, text=True, timeout=120, env=_env(env_extra))


def _assert_publishes(origin, a, env_extra=None):
    """The positive control: the same fixture, without the refusing condition, does publish."""
    r = _publish(a, env_extra=env_extra)
    assert r.returncode == 0, _out(r)
    assert _carrier(origin) == _tip(a), _out(r)


# --------------------------------------------------------------------------------------------------
# the push mode
# --------------------------------------------------------------------------------------------------


def test_a_worker_code_commit_is_published_without_moving_anything(tmp_path):
    origin, a, _b = _pair(tmp_path)
    main_before = _origin_main(origin)
    _commit_file(a, "core/scripts/fix.py", "x = 1\n", "fix: a worker's framework edit")
    head = _tip(a)

    r = _publish(a)

    assert r.returncode == 0, _out(r)
    assert _carrier(origin) == head, _out(r)
    assert _origin_main(origin) == main_before, "the shared branch was pushed"
    assert _tip(a) == head
    assert _merges(a) == "0"
    assert (a / ".git" / MARKER).read_text(encoding="utf-8").strip() == f"{head} {SID}"
    assert r.stdout == "", "a normal publish surfaces nothing"
    assert "worker-publish: 1 unpublished commit(s) changing a path outside agents/" in r.stderr


def test_commits_that_touch_only_agents_are_not_published(tmp_path):
    origin, a, _b = _pair(tmp_path)
    _commit_file(a, "agents/alpha/journal.jsonl", "{}\n", "chore(alpha): pre-merge churn")
    _commit_file(a, "agents/alpha/experience.jsonl", "{}\n", "chore(alpha): more churn")

    r = _publish(a)

    assert r.returncode == 0 and _carrier(origin) == "", _out(r)
    assert r.stdout == ""
    _commit_file(a, ".claude/skills/x/SKILL.md", "# x\n", "fix: a skill edit")
    _assert_publishes(origin, a)


def test_a_code_commit_behind_later_merges_of_origin_is_published(tmp_path):
    """The measured shape: a Body commits a fix, then keeps merging origin/main into its branch,
    so HEAD is a merge and the fix sits below it."""
    origin, a, b = _pair(tmp_path)
    _commit_file(a, "core/scripts/worker_execute.py", "fix\n", "fix(worker): the stranded fix")
    fix = _tip(a)
    for n in (1, 2):
        _commit_file(b, f"peer{n}.txt", "p\n", f"peer commit {n}")
        _must(b, "push", "-q", "origin", "main")
        _must(a, "fetch", "-q", "origin")
        _must(a, "merge", "-q", "--no-ff", "-m", "Merge remote-tracking branch 'origin/main'", "origin/main")
    head = _tip(a)
    assert head != fix and _merges(a) == "2"

    _assert_publishes(origin, a)

    assert _git(origin, "merge-base", "--is-ancestor", fix, REF).returncode == 0
    assert _tip(a) == head, "HEAD moved"


def test_a_fix_whose_change_a_later_merge_dropped_is_still_published(tmp_path):
    """The other measured shape: a merge resolution took origin's side of the fixed file, so HEAD's
    tree no longer holds the fix and the fix commit is its only copy. Default history
    simplification follows the merge's TREESAME parent and would prune that commit from the count;
    --full-history keeps it, and publishing HEAD keeps the only copy reachable."""
    origin, a, b = _pair(tmp_path)
    _commit_file(a, "core/scripts/w.py", "v0\n", "w v0")
    _must(a, "push", "-q", "origin", "main")
    _must(b, "pull", "-q", "origin", "main")
    _commit_file(a, "core/scripts/w.py", "fix\n", "fix(worker): the only copy")
    fix = _tip(a)
    _commit_file(b, "core/scripts/w.py", "peer\n", "peer rewrite")
    _must(b, "push", "-q", "origin", "main")
    _must(a, "fetch", "-q", "origin")
    _must(a, "merge", "-q", "--no-ff", "-X", "theirs", "-m", "Merge remote-tracking branch 'origin/main'",
          "origin/main")
    assert _must(a, "diff", "--name-only", "origin/main", "HEAD") == "", "the merge kept a's side"

    _assert_publishes(origin, a)

    assert _git(origin, "merge-base", "--is-ancestor", fix, REF).returncode == 0


def test_neither_the_probe_nor_the_bulk_hold_stops_a_worker(tmp_path):
    """A worker runs here by definition, and Phase 3.8 pushes the same HEAD with no hold, so the
    --publish-assistant probe and bulk limit do not apply. The probe is not even asked."""
    origin, a, _b = _pair(tmp_path)
    probe_env, calls = _probe(tmp_path, "worker - a worker Body runs here (ab12cd34)")
    for n in range(1, 5):
        _commit_file(a, f"core/scripts/f{n}.py", "x\n", f"fix {n}")

    _assert_publishes(origin, a, env_extra={**probe_env, "ITERATION_PUSH_BULK_ALARM": "2"})

    assert not calls.exists(), "the claim probe was asked"


def test_an_open_merge_publishes_nothing_and_says_so(tmp_path):
    """: the hold is said on stdout, never a silent success (test_worker_publish_held_state.py)."""
    origin, a, _b = _pair(tmp_path)
    _commit_file(a, "core/scripts/fix.py", "x\n", "fix")
    merge_head = a / ".git" / "MERGE_HEAD"
    merge_head.write_text(_tip(a) + "\n", encoding="utf-8")

    r = _publish(a)

    assert r.returncode == 1 and _carrier(origin) == "", _out(r)
    assert r.stdout.startswith("WORKER-PUBLISH-HELD n=1 state=merge repair="), _out(r)
    assert "worker-publish: a git operation is in progress (MERGE_HEAD) — HELD" in r.stderr
    merge_head.unlink()
    _assert_publishes(origin, a)


def test_the_same_head_is_published_once_and_a_new_code_commit_again(tmp_path):
    origin, a, _b = _pair(tmp_path)
    _commit_file(a, "core/scripts/one.py", "1\n", "one")
    _assert_publishes(origin, a)
    _must(origin, "update-ref", "-d", REF)  # as if the reducer had consumed and retired it

    r = _publish(a)

    assert r.returncode == 0 and _carrier(origin) == "", "an already published HEAD was pushed again"
    _commit_file(a, "agents/alpha/journal.jsonl", "{}\n", "churn after the publish")
    r = _publish(a)
    assert r.returncode == 0 and _carrier(origin) == "", "an agents/-only commit re-published"
    _commit_file(a, "core/scripts/two.py", "2\n", "two")
    _assert_publishes(origin, a)


def test_a_head_phase_38_already_carried_is_not_pushed_again(tmp_path):
    """Phase 3.8's own push (--push-worker-ref) records the HEAD it carried in the marker the close
    reads, so once the reducer has drained and retired the ref the close does not re-create it."""
    origin, a, _b = _pair(tmp_path)
    _commit_file(a, "core/scripts/fix.py", "x\n", "fix")
    r = subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(a), "--push-worker-ref", "--worker-ref-agent", AGENT,
         "--worker-ref-sid", SID, "--fetch-interval-min", "0"],
        capture_output=True, text=True, timeout=120, env=_env())
    assert _carrier(origin) == _tip(a), _out(r)
    _must(origin, "update-ref", "-d", REF)  # the reducer drained and retired it

    r = _publish(a)

    assert r.returncode == 0 and _carrier(origin) == "", "a HEAD Phase 3.8 carried was pushed again"
    assert "publishing on the carrier ref" not in r.stderr, _out(r)
    _commit_file(a, "core/scripts/two.py", "2\n", "two")
    _assert_publishes(origin, a)


def test_a_new_session_publishes_the_same_head_on_its_own_ref(tmp_path):
    """The marker names the session: a carrier ref is per session, so a Body restarted onto a new
    session with the same unpublished HEAD publishes it on the new session's ref."""
    origin, a, _b = _pair(tmp_path)
    _commit_file(a, "core/scripts/fix.py", "x\n", "fix")
    _assert_publishes(origin, a)
    sid2 = "0a1b2c3d4e5f60718293a4b5c6d7e8f9"

    r = subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(a), "--publish-worker", "--strict",
         "--worker-ref-agent", AGENT, "--worker-ref-sid", sid2],
        capture_output=True, text=True, timeout=120, env=_env())

    assert r.returncode == 0, _out(r)
    ref2 = _git(origin, "rev-parse", "--verify", "-q", f"refs/workers/{AGENT}/{sid2}")
    assert ref2.stdout.strip() == _tip(a), _out(r)
    assert _carrier(origin) == _tip(a), "the first session's ref moved"


def test_a_held_index_lock_neither_stops_the_publish_nor_is_touched(tmp_path):
    """A carrier push reads no index, so the worker seat, like the assistant seat, skips the
    index.lock gate: it neither waits on a lock another git command holds nor clears one."""
    origin, a, _b = _pair(tmp_path)
    _commit_file(a, "core/scripts/fix.py", "x\n", "fix")
    lock = a / ".git" / "index.lock"
    lock.write_text("", encoding="utf-8")

    _assert_publishes(origin, a)

    assert lock.exists(), "the publish removed an index.lock"


def test_a_failed_push_is_surfaced_once_and_leaves_no_marker(tmp_path):
    origin, a, _b = _pair(tmp_path)
    reject = origin / "hooks" / "pre-receive"
    reject.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8", newline="\n")
    reject.chmod(0o755)
    _commit_file(a, "core/scripts/fix.py", "x\n", "fix")

    first = subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(a), "--publish-worker",
         "--worker-ref-agent", AGENT, "--worker-ref-sid", SID],
        capture_output=True, text=True, timeout=120, env=_env())
    again = subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(a), "--publish-worker",
         "--worker-ref-agent", AGENT, "--worker-ref-sid", SID],
        capture_output=True, text=True, timeout=120, env=_env())

    assert first.returncode == 0, "fail-soft: a close must never fail on its publish"
    assert first.stdout == "WORKER-PUBLISH-FAILED n=1\n", _out(first)
    assert again.stdout == "", "the same failure was surfaced twice"
    assert not (a / ".git" / MARKER).exists()
    assert not (a / ".git" / "iteration-push-assistant-said").exists(), "the seats share a said-file"
    reject.unlink()
    _assert_publishes(origin, a)


def test_an_unresolved_identity_publishes_nothing_and_says_so(tmp_path):
    origin, a, _b = _pair(tmp_path)
    _commit_file(a, "core/scripts/fix.py", "x\n", "fix")

    r = subprocess.run([BASH, str(PUSH_SH), "--repo", str(a), "--publish-worker"],
                       capture_output=True, text=True, timeout=120, env=_env())

    assert r.returncode == 0 and _carrier(origin) == "", _out(r)
    assert r.stdout == "WORKER-PUBLISH-FAILED n=1\n", _out(r)
    assert "--push-worker-ref: REFUSED" in r.stderr
    _assert_publishes(origin, a)


# --------------------------------------------------------------------------------------------------
# the do_verify wiring (structural, with controls)
# --------------------------------------------------------------------------------------------------


def _do_verify_body() -> str:
    lines = ICLOSE.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("do_verify()"))
    end = next(i for i in range(start + 1, len(lines)) if lines[i] == "}")
    return re.sub(r"\\\n\s*", " ", "\n".join(lines[start:end]))


def _publish_calls(body: str):
    return [line.strip() for line in body.splitlines()
            if "--publish-worker" in line and not line.strip().startswith("#")]


def test_the_do_verify_extraction_is_not_vacuous():
    body = _do_verify_body()
    assert body.startswith("do_verify()"), body[:80]
    assert len(body.splitlines()) > 100, "do_verify body implausibly short"
    assert "do_state_update()" not in body


def test_do_verify_publishes_for_a_worker_outside_a_drain():
    body = _do_verify_body()
    calls = _publish_calls(body)
    assert len(calls) == 1, f"expected exactly one --publish-worker call in do_verify: {calls}"
    call = calls[0]
    assert "iteration-push.sh" in call and "--repo" in call, call
    preceding = body[:body.index(call)]
    guard = preceding[preceding.rindex("if "):]
    assert re.search(r'"\$\{BODY_ROLE:-\}"\s*==\s*"worker"', guard), f"not guarded by a worker role test: {guard!r}"
    assert "!=" not in guard, f"the role or drain test is inverted: {guard!r}"
    assert '-z "$DRAIN"' in guard, f"a drain would publish the drainer's HEAD: {guard!r}"
    assert "GOAL_STATUS" not in guard, "code commits strand however the unit closed"
    assert "|| true" in call, "a publish failure must never fail the close"
    cap = re.search(r"ITERATION_PUSH_TIMEOUT_S=(\d+) ", call)
    assert cap and int(cap.group(1)) <= 60, f"an unreachable remote would hold the close for the 120 s default: {call}"


def test_the_publish_runs_before_the_worker_auto_override_is_recorded():
    """The ledger reason says HEAD was pushed; the push comes first so the reason is true."""
    body = _do_verify_body()
    claim = 'AUTO_OVERRIDE_UNCOMMITTED="auto: worker Body'
    assert body.count(claim) == 1, "the worker auto-override reason moved or was renamed"
    assert body.index(_publish_calls(body)[0]) < body.index(claim)
