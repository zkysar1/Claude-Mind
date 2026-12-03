""" -- the push age floor holds without a close.

The defect: iteration-push.sh judged its freshness floor (a lone commit must not sit unpushed for
hours) only when a loop CLOSED, because iteration-close.sh is its one caller. A loop inside one long
iteration, or one that reached no close, kept a commit as old as it got: origin/main sat still 2 h
13 min on 2026-10-14 while four loops each deferred, with 0 staged entries, no MERGE_HEAD and no
index.lock (rb-11781 had recorded the same mechanism). The out-of-loop `--ff-only` tick now hands the
SAME push path a branch that is safe to push.

Every "did not push" assertion below carries a positive control on the same fixture shape with the
unsafe condition absent (guard-4166), so none of them can pass on a fixture that could never push.
The fixtures are hermetic: a bare origin plus two clones, nothing touches the live tree or remote.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
for _p in (str(CORE_SCRIPTS), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _bash_helpers import BASH  # noqa: E402

PUSH_SH = CORE_SCRIPTS / "iteration-push.sh"

_PUSHER = "pusher - alpha is RUNNING here and no worker Body is, so its own close pushes the shared branch"


@pytest.fixture(autouse=True)
def dead_daemon_hop(tmp_path_factory, monkeypatch):
    """: BODY_WM_PATH stops at the daemon hop (guard-2617), so a script run here that writes working
    memory through the daemon would write the LIVE one. Point the hop (RT_DIR) at a port nothing serves."""
    rt_dir = tmp_path_factory.mktemp("no-daemon")
    (rt_dir / "daemon.port").write_text("1", encoding="utf-8")
    for name in ("RT_PORT_FILE", "RT_PID_FILE", "RT_PARENT_PID_FILE", "RT_SPAWN_LOG"):   # an inherited one overrides RT_DIR
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("RT_DIR", str(rt_dir))
    monkeypatch.setenv("RUNTIME_DIR", str(rt_dir))
    monkeypatch.setenv("RT_NO_AUTOSPAWN", "1")
    return rt_dir


def test_the_daemon_hop_goes_nowhere(dead_daemon_hop):
    """Positive control for dead_daemon_hop: the runtime the wrappers source reads this dir, and nothing serves it."""
    r = subprocess.run([BASH, "-c", 'source "$1" && printf "%s\n" "$RT_DIR" && { rt_is_up && echo up || echo down; }',
                        "_", (CORE_SCRIPTS / "_runtime.sh").as_posix()], capture_output=True, text=True, timeout=60)
    assert r.stdout.splitlines() == [str(dead_daemon_hop), "down"], r.stdout + r.stderr


def _git(repo, *args, env=None):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          timeout=60, env=env)


def _must(repo, *args, env=None):
    r = _git(repo, *args, env=env)
    assert r.returncode == 0, f"git {' '.join(args)} failed: {r.stderr}"
    return r.stdout.strip()


def _tip(repo, ref="HEAD"):
    return _must(repo, "rev-parse", ref)


def _origin_main(origin):
    return _must(origin, "rev-parse", "main")


def _commit_file(repo, rel, content, msg):
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8", newline="\n")
    _must(repo, "add", rel)
    _must(repo, "commit", "-q", "-m", msg, "--", rel)


def _commit_aged(repo, rel, minutes_ago):
    """A commit whose committer date is minutes_ago minutes back: the age the floor reads."""
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"{rel} {minutes_ago}\n", encoding="utf-8", newline="\n")
    when = int(time.time()) - minutes_ago * 60
    env = dict(os.environ, GIT_COMMITTER_DATE=f"{when} +0000", GIT_AUTHOR_DATE=f"{when} +0000")
    _must(repo, "add", rel)
    _must(repo, "commit", "-q", "-m", f"aged {minutes_ago}m: {rel}", "--", rel, env=env)


def _pair(tmp_path, name="fx"):
    """bare origin + the tick's box (a) + a peer (b), one shared base commit."""
    root = tmp_path / name
    root.mkdir()
    origin = root / "origin.git"
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(origin)],
                   capture_output=True, text=True, check=True)
    clones = []
    for who in ("boxA", "peerB"):
        c = root / who
        subprocess.run(["git", "clone", "-q", str(origin), str(c)],
                       capture_output=True, text=True, check=True)
        _must(c, "config", "user.name", f"test-{who}")
        _must(c, "config", "user.email", f"{who}@test.local")
        clones.append(c)
    a, b = clones
    _commit_file(a, "base.txt", "base\n", "base commit")
    _must(a, "push", "-q", "-u", "origin", "main")
    _must(b, "pull", "-q", "origin", "main")
    _must(b, "branch", "-q", "--set-upstream-to=origin/main", "main")
    return origin, a, b


def _probe(tmp_path, answer, name="probe", meanwhile=""):
    """A stand-in for tick_claim_probe.py (the tests-only ITERATION_PUSH_CLAIM_PROBE seam). It prints
    answer and records every argv, so a test can say whether the licence was asked and how.
    meanwhile is shell it runs before answering: what happens in the repos while the licence is asked."""
    stub = tmp_path / f"{name}.sh"
    calls = tmp_path / f"{name}.calls"
    stub.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> " + shlex.quote(calls.as_posix())
                    + "\n" + meanwhile + "\ncat <<'EOF'\n" + answer + "\nEOF\n", encoding="utf-8", newline="\n")
    return {"ITERATION_PUSH_CLAIM_PROBE": str(stub)}, calls


def _env(extra=None):
    env = dict(os.environ)
    for k in ("MIND_SID", "MIND_AGENT", "BODY_WM_PATH", "ITERATION_PUSH_BULK_ALARM",
              "ITERATION_PUSH_MAX_AGE_MIN", "ITERATION_PUSH_CLAIM_PROBE"):
        env.pop(k, None)
    env["STORAGE_BACKEND"] = "local"   # guard-955: a test never inherits own-cloud
    env.update(extra or {})
    return env


def _tick(repo, probe_env, *extra, env_extra=None):
    """The cron shape: no session, no agent binding, --repo explicit, --ff-only."""
    return subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(repo), "--ff-only", "--fetch-interval-min", "0", *extra],
        capture_output=True, text=True, timeout=120,
        env=_env({**(probe_env or {}), **(env_extra or {})}))


def _loop_push(repo, *extra):
    """The loop's own call shape: no --ff-only, fetch always, one commit is enough."""
    return subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(repo), "--min-commits", "1", "--fetch-interval-min", "0", *extra],
        capture_output=True, text=True, timeout=120, env=_env())


def _out(r):
    return r.stdout + r.stderr


def _merges(repo):
    return _must(repo, "rev-list", "--merges", "--count", "HEAD")


# --------------------------------------------------------------------------- #
# outcome 1: the tick pushes a lone commit past the floor with NO close running
# --------------------------------------------------------------------------- #
def test_a_lone_commit_past_the_floor_is_pushed_by_the_tick_with_no_close_running(tmp_path):
    origin, a, b = _pair(tmp_path)
    _commit_aged(a, "local.txt", 30)
    head = _tip(a)
    env, calls = _probe(tmp_path, _PUSHER)
    r = _tick(a, env, "--strict")       # nothing but the tick runs: no iteration-close, no loop
    out = _out(r)
    assert r.returncode == 0, out
    assert _origin_main(origin) == head, f"the tick did not push the 30 min old commit: {out}"
    assert "handing the push to the loop's own push path (g-115-12523)" in out, out
    assert "push OK: origin/main now at" in out, out
    assert _tip(a) == head and _merges(a) == "0", f"the tick moved HEAD: {out}"
    assert "--pusher" in calls.read_text(encoding="utf-8"), "the licence was never asked for"
    # CONTROL: the same fixture shape with a YOUNG commit. The floor is what decides, and the
    # licence is not even asked for.
    origin2, a2, b2 = _pair(tmp_path, "young")
    _commit_aged(a2, "local.txt", 1)
    env2, calls2 = _probe(tmp_path, _PUSHER, "probe-young")
    r2 = _tick(a2, env2, "--strict")
    out2 = _out(r2)
    assert r2.returncode == 0, out2
    assert _origin_main(origin2) != _tip(a2), f"a 1 min old commit was pushed by the tick: {out2}"
    assert "ff-only tick: up to date with origin/main (ahead 1)" in out2, out2
    assert not calls2.exists(), "a commit under the floor asked for a licence"


def test_the_floor_is_the_loops_own_floor_and_follows_max_age_min(tmp_path):
    origin, a, b = _pair(tmp_path)
    _commit_aged(a, "local.txt", 30)
    before = _origin_main(origin)
    env, _ = _probe(tmp_path, _PUSHER)
    r = _tick(a, env, "--strict", "--max-age-min", "45")
    assert _origin_main(origin) == before, f"a 30 min old commit passed a 45 min floor: {_out(r)}"
    # CONTROL: the same commit against a 20 min floor
    r2 = _tick(a, env, "--strict", "--max-age-min", "20")
    assert _origin_main(origin) == _tip(a), _out(r2)


# --------------------------------------------------------------------------- #
# outcome 2: no push under each unsafe condition, a push when it is absent
# --------------------------------------------------------------------------- #
def _make_unsafe(kind, origin, a, b):
    if kind == "staged":
        (a / "staged.txt").write_text("s\n", encoding="utf-8", newline="\n")
        _must(a, "add", "staged.txt")
    elif kind == "merge_head":
        (a / ".git" / "MERGE_HEAD").write_text(_tip(a) + "\n", encoding="utf-8", newline="\n")
    elif kind == "index_lock":
        (a / ".git" / "index.lock").write_text("", encoding="utf-8")
    elif kind == "behind":
        _commit_file(b, "up.txt", "up\n", "B: up")
        _must(b, "push", "-q", "origin", "main")
    else:
        raise AssertionError(kind)


_EXPECT = {
    "staged": "something is staged, so a session is mid-commit",
    "merge_head": "ff-only tick: a merge is in progress (MERGE_HEAD)",
    "index_lock": "index.lock held",
    "behind": "ff-only tick: NOT a fast-forward (ahead 1, behind 1)",
}


@pytest.mark.parametrize("kind", ["staged", "merge_head", "index_lock", "behind"])
def test_no_push_under_each_unsafe_condition_and_a_push_without_it(tmp_path, kind):
    origin, a, b = _pair(tmp_path, "unsafe")
    _commit_aged(a, "local.txt", 30)
    _make_unsafe(kind, origin, a, b)
    head, origin_tip = _tip(a), _origin_main(origin)
    env, _ = _probe(tmp_path, _PUSHER, "probe-unsafe")
    r = _tick(a, env, "--strict")
    out = _out(r)
    assert r.returncode == 0, out
    assert _origin_main(origin) == origin_tip, f"the tick pushed under {kind}: {out}"
    assert _tip(a) == head and _merges(a) == "0", f"the tick moved HEAD under {kind}: {out}"
    assert _EXPECT[kind] in out, out
    # CONTROL: the same fixture shape, the unsafe condition absent: the push happens.
    origin2, a2, b2 = _pair(tmp_path, "control")
    _commit_aged(a2, "local.txt", 30)
    env2, _ = _probe(tmp_path, _PUSHER, "probe-control")
    r2 = _tick(a2, env2, "--strict")
    out2 = _out(r2)
    assert r2.returncode == 0, out2
    assert _origin_main(origin2) == _tip(a2), f"the control never pushed, so {kind} proved nothing: {out2}"


def test_an_unstaged_edit_does_not_stop_the_push_because_a_loop_box_is_never_clean(tmp_path):
    origin, a, b = _pair(tmp_path)
    _commit_aged(a, "local.txt", 30)
    (a / "base.txt").write_text("edited, never staged\n", encoding="utf-8", newline="\n")
    assert _git(a, "status", "--porcelain", "--untracked-files=no").stdout.startswith(" M"), "fixture is not dirty"
    head = _tip(a)
    env, _ = _probe(tmp_path, _PUSHER)
    r = _tick(a, env, "--strict")
    out = _out(r)
    assert r.returncode == 0, out
    assert _origin_main(origin) == head, f"a dirty tree stopped the push: {out}"
    # the tick pushed commits and touched nothing else: the edit is still there, still unstaged
    assert (a / "base.txt").read_text(encoding="utf-8") == "edited, never staged\n"
    assert _must(a, "diff", "--cached", "--name-only") == ""
    assert _git(a, "status", "--porcelain", "--untracked-files=no").stdout.startswith(" M")


@pytest.mark.parametrize("name,answer", [
    ("worker", "worker - a worker Body runs here (ab12cd34): its loop publishes a worker ref, never the shared branch"),
    ("noloop", "noloop - no loop runs here: 1 agent(s) configured, none RUNNING"),
    ("unknown", "unknown - probe failed: RuntimeError: boom"),
    ("claim-answer", "none alpha no in-flight row for this box's 1 Body session(s)"),
    ("silent", ""),
])
def test_a_box_the_probe_does_not_license_is_never_pushed_from_a_tick(tmp_path, name, answer):
    origin, a, b = _pair(tmp_path, "nolicence")
    _commit_aged(a, "local.txt", 30)
    origin_tip = _origin_main(origin)
    env, calls = _probe(tmp_path, answer, "probe-no")
    r = _tick(a, env, "--strict")
    out = _out(r)
    assert r.returncode == 0, out
    assert _origin_main(origin) == origin_tip, f"a {name!r} answer licensed a push: {out}"
    assert "is not licensed to push the shared branch from a tick" in out, out
    assert "--pusher" in calls.read_text(encoding="utf-8"), "the licence was never asked for"
    # CONTROL: the same fixture shape, the probe answering pusher
    origin2, a2, b2 = _pair(tmp_path, "licensed")
    _commit_aged(a2, "local.txt", 30)
    env2, _ = _probe(tmp_path, _PUSHER, "probe-yes")
    r2 = _tick(a2, env2, "--strict")
    assert _origin_main(origin2) == _tip(a2), _out(r2)


def test_a_crashing_probe_is_no_licence(tmp_path):
    origin, a, b = _pair(tmp_path)
    _commit_aged(a, "local.txt", 30)
    origin_tip = _origin_main(origin)
    stub = tmp_path / "crash.sh"
    stub.write_text("#!/usr/bin/env bash\nexit 3\n", encoding="utf-8", newline="\n")
    r = _tick(a, {"ITERATION_PUSH_CLAIM_PROBE": str(stub)}, "--strict")
    assert _origin_main(origin) == origin_tip, _out(r)
    assert "is not licensed to push the shared branch from a tick: no answer" in _out(r), _out(r)


def test_a_bulk_push_is_never_made_silently_by_the_tick(tmp_path):
    origin, a, b = _pair(tmp_path, "bulk")
    for i in range(3):
        _commit_aged(a, f"l{i}.txt", 30 - i)
    origin_tip = _origin_main(origin)
    env, calls = _probe(tmp_path, _PUSHER, "probe-bulk")
    r = _tick(a, env, "--strict", env_extra={"ITERATION_PUSH_BULK_ALARM": "3"})
    out = _out(r)
    assert r.returncode == 0, out
    assert _origin_main(origin) == origin_tip, f"3 unpushed commits at an alarm of 3 were pushed: {out}"
    assert "a bulk push is never silent (guard-1145)" in out, out
    assert not calls.exists(), "the depth cutoff is judged before the licence is asked for"
    # CONTROL: an alarm one above the depth lets the same three commits go
    origin2, a2, b2 = _pair(tmp_path, "bulk-control")
    for i in range(3):
        _commit_aged(a2, f"l{i}.txt", 30 - i)
    env2, _ = _probe(tmp_path, _PUSHER, "probe-bulk2")
    r2 = _tick(a2, env2, "--strict", env_extra={"ITERATION_PUSH_BULK_ALARM": "4"})
    assert _origin_main(origin2) == _tip(a2), _out(r2)


# --------------------------------------------------------------------------- #
# the tick never merges, and never takes the loop's bookkeeping
# --------------------------------------------------------------------------- #
def test_a_rejected_push_is_logged_and_never_merged_by_the_tick(tmp_path):
    origin, a, b = _pair(tmp_path, "rejected")
    _commit_aged(a, "local.txt", 30)
    _commit_file(b, "up.txt", "up\n", "B: up")
    _must(b, "push", "-q", "origin", "main")        # origin moves; boxA's tracking ref is now stale
    head, origin_tip = _tip(a), _origin_main(origin)
    env, _ = _probe(tmp_path, _PUSHER, "probe-rej")
    # --no-fetch: the tick sees the stale ref, as it does when origin moves after its own fetch
    r = _tick(a, env, "--strict", "--no-fetch")
    out = _out(r)
    assert r.returncode == 1, out
    assert "ff-only tick: push FAILED" in out and "nothing was merged" in out, out
    assert _tip(a) == head and _merges(a) == "0", f"the tick merged under a running loop: {out}"
    assert not (a / "up.txt").exists(), out
    assert _origin_main(origin) == origin_tip, out
    # CONTROL: the loop's own call shape on the same state recovers by merging and pushing, so the
    # tick's refusal to merge is its rule and not a fixture that could never merge.
    r2 = _loop_push(a, "--strict")
    assert r2.returncode == 0, _out(r2)
    assert (a / "up.txt").exists() and _origin_main(origin) == _tip(a), _out(r2)


def test_a_fetch_landing_while_the_licence_is_asked_is_never_merged_by_the_tick(tmp_path):
    """: the tick counts 0 behind, then asks the licence. A peer's push that the loop
    fetches in between moves origin/main, and the push path's own count must not integrate for a tick."""
    origin, a, b = _pair(tmp_path, "midfetch")
    _commit_aged(a, "local.txt", 30)
    _commit_file(b, "up.txt", "up\n", "B: up")      # unpushed until the licence is asked
    head = _tip(a)
    meanwhile = ("git -C " + shlex.quote(b.as_posix()) + " push -q origin main >/dev/null && "
                 "git -C " + shlex.quote(a.as_posix()) + " fetch -q origin main >/dev/null")
    env, calls = _probe(tmp_path, _PUSHER, "probe-midfetch", meanwhile)
    r = _tick(a, env, "--strict")
    out = _out(r)
    assert calls.exists(), "the licence was never asked for"
    assert "ff-only tick: 1 ahead, 0 behind" in out, f"the tick did not count 0 behind first: {out}"
    assert _git(a, "merge-base", "--is-ancestor", _tip(b), "origin/main").returncode == 0, f"the mid-run fetch never moved origin/main: {out}"
    assert _tip(a) == head and _merges(a) == "0", f"the tick merged under a running loop: {out}"
    assert not (a / "up.txt").exists(), out
    assert _origin_main(origin) == _tip(b), f"the tick pushed over the peer's commit: {out}"
    assert r.returncode == 1, out
    assert "ff-only tick: origin/main is now 1 commit(s) ahead of main" in out, out
    assert "nothing merged, nothing pushed" in out, out
    # CONTROL: the loop's own call shape on the same state integrates and pushes
    r2 = _loop_push(a, "--strict")
    assert r2.returncode == 0, _out(r2)
    assert (a / "up.txt").exists() and _origin_main(origin) == _tip(a), _out(r2)


def test_dry_run_reports_the_push_and_makes_none(tmp_path):
    origin, a, b = _pair(tmp_path)
    _commit_aged(a, "local.txt", 30)
    origin_tip = _origin_main(origin)
    env, _ = _probe(tmp_path, _PUSHER)
    r = _tick(a, env, "--strict", "--dry-run")
    out = _out(r)
    assert r.returncode == 0, out
    assert "dry-run: WOULD push main -> origin (1 ahead, oldest 30m old)" in out, out
    assert _origin_main(origin) == origin_tip, out
    # CONTROL: without the flag the same fixture pushes
    r2 = _tick(a, env, "--strict")
    assert _origin_main(origin) == _tip(a), _out(r2)


def test_the_tick_leaves_the_loops_streak_alone_and_the_loop_clears_it(tmp_path):
    results = {}
    for who in ("tick", "loop"):
        origin, a, b = _pair(tmp_path, who)
        _commit_aged(a, "local.txt", 30)
        streak = a / ".git" / "iteration-push-defer-streak"
        streak.write_text("2\n", encoding="utf-8", newline="\n")
        if who == "tick":
            env, _ = _probe(tmp_path, _PUSHER, "probe-streak")
            r = _tick(a, env, "--strict")
        else:
            r = _loop_push(a, "--strict")
        assert r.returncode == 0, _out(r)
        assert _origin_main(origin) == _tip(a), f"{who} never pushed: {_out(r)}"
        results[who] = streak.exists()
    assert results == {"tick": True, "loop": False}, results


def test_help_names_the_licence_a_cron_caller_must_have():
    r = subprocess.run([BASH, str(PUSH_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert "tick_claim_probe.py --pusher" in r.stdout and "g-115-12523" in r.stdout, r.stdout
