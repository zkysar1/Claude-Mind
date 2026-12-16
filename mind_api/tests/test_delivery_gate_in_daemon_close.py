"""The delivery gate on the daemon's close path (): the LIVE write path.

WHAT WAS BROKEN. A goal's registered commit_sha is what the delivery gate (g-306-442) reads to
decide whether a closed blocker's work has reached the target branch, and a blocker whose work is
definitively not there keeps its dependents blocked. Two defects let a worker's first close
release them anyway:
  1. The close registered the sha in a flush AFTER the terminal status write, so the cascade that
     runs inside that write never saw it.
  2. The daemon's cascade (_clear_stale_blockers_inline) had no delivery gate at all. Only the CLI
     twin in core/scripts/aspirations.py had one, and the repository's tests pinned only that twin
     (guard-547, guard-2323: a fix wired into one door is inert on the other).

WHAT THIS FILE PROVES, against the real daemon handler, the real update-goal wrapper and a real
git repository (the unit's commit exists in that repository and is not reachable from origin/main;
nothing is stubbed except where a test says so):
  - a close that carries the unit's sha on the status write keeps the dependent blocked and prints
    the delivery-hold line; the same close with no sha releases it (the control);
  - the verdict comes from git: a sha only on a local branch or a worker ref holds, a sha that
    reached origin/main or is unknown to the checkout releases (fail open);
  - a sha registered by an earlier field write holds on a plain close, which isolates defect 2;
  - the daemon asks about the checkout it runs in and WITHOUT fetching, because it asks inside the
    goal store's write lock;
  - a malformed or misplaced sha companion is refused and writes nothing;
  - the real wrapper carries --commit-sha to the daemon and refuses what it cannot carry;
  - both twins agree, and the callers that pass no repository (archive sweeps) still release on
    status alone.

WHICH SABOTAGE REDDENS WHICH CASE (guard-2435). Measured 2026-12-12 on a scratch copy of the tree with
core/scripts/mutation-partition-proof.sh (restore byte-verified after every mutant). Cases are named by
a substring of their test name.

  sabotage                                                red cases
  daemon: cascade called without `repo=`                  registers_an_unlanded_sha_keeps_the_dependent, lower_cased,
                                                          on_no_remote_branch_holds (2), earlier_field_write_holds,
                                                          asks_about_its_own_checkout, real_wrapper_carries_the_sha
  daemon: companion sha never applied                     the same without earlier_field_write_holds, plus
                                                          delivered_or_unreadable_releases (2), 1 in the e2e file
  daemon: gate on although the caller names no repo       caller_that_names_no_repository
  daemon: cascade runs on any status                      a_close_that_is_not_terminal
  daemon: the ask fetches                                 asks_about_its_own_checkout
  daemon: sha shape unchecked                             malformed_or_misplaced[value0..3]
  daemon: placement unchecked (status completed)          malformed_or_misplaced[value4]
  wrapper: drops the sha before the request               real_wrapper_carries_the_sha, 1 in the e2e file
  wrapper: sha shape unchecked                            real_wrapper_refuses[args0-2], [args1-2]
  wrapper: placement unchecked                            real_wrapper_refuses[args4-1]
  gate: a blocker with no sha holds                       same_close_with_no_registered_sha,
                                                          real_wrapper_without_the_flag, 1 in cli_door,
                                                          2 in the e2e file
  gate: a probe that raises holds                         a_prober_that_raises_releases
  gate: an undecided verdict holds                        every_verdict_but_a_definitive_stranding (3),
                                                          delivered_or_unreadable[unknown to the checkout],
                                                          both_twins[ABSENT, INCONCLUSIVE] (4)
  gate: LANDED holds                                      every_verdict_but_a_definitive_stranding[LANDED],
                                                          delivered_or_unreadable[reached origin/main],
                                                          both_twins[LANDED] (2)
  gate: no stranding verdict holds                        the 7 hold cases above, both_twins[STRANDED_*] (6),
                                                          1 in cli_door
  gate: sha regex, `fullmatch`, str() coercion            malformed_or_misplaced[value1], [value2], [value3]
  gate: no-fetch option never passed, or dropped          asks_about_its_own_checkout

Two cases no single-line sabotage isolates: real_wrapper_refuses[args2-2] (an empty value; its guard line
`if [ -z "${2-}" ]; then` occurs twice in the wrapper) and [args3-1] (a skipped status with a sha, which
the wrapper AND the daemon each refuse, so either alone is enough).

Run: STORAGE_BACKEND=local python -m pytest mind_api/tests/test_delivery_gate_in_daemon_close.py -q
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = REPO_ROOT / "core" / "scripts"
UPDATE_WRAPPER = SCRIPTS / "aspirations-update-goal.sh"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import _delivery_gate as dg  # noqa: E402

BLOCKER = "g-777-1"
DEP = "g-777-2"
UNKNOWN_SHA = "0123456789abcdef0123456789abcdef01234567"


def _post(port, path, query, body, *, agent="alpha", timeout=15):
    qs = urllib.parse.urlencode(query)
    url = f"http://127.0.0.1:{port}{path}?{qs}" if qs else f"http://127.0.0.1:{port}{path}"
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", agent)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _update_goal(port, field, value, gid=BLOCKER):
    return _post(port, "/v1/aspirations/update-goal", {"id": gid, "field": field, "source": "world"},
                 json.dumps(value).encode("utf-8"))


def _add_goal(port, gid, title):
    code, body = _post(port, "/v1/aspirations/add-goal", {"asp_id": "asp-001", "source": "world"},
                       json.dumps({"id": gid, "title": title, "status": "pending",
                                   "origin_signal": "user_directive"}).encode("utf-8"))
    assert code == 200, body


def _git(root, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=root,
                          check=True, capture_output=True, text=True, timeout=60).stdout.strip()


def _make_repo(root):
    """origin/main holds one commit; the blocker's own commit sits on top of it, never pushed.
    Returns (landed sha, the unit's own sha)."""
    _git(root, "init", "-q")
    _git(root, "commit", "-q", "--allow-empty", "-m", "init")
    _git(root, "branch", "-m", "trunk")
    landed = _git(root, "rev-parse", "HEAD")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(root, "commit", "-q", "--allow-empty", "-m", f"fix({BLOCKER}): the blocker's own change")
    return landed, _git(root, "rev-parse", "HEAD")


def _seed_dependent(project_root):
    """One goal blocked by the blocker, the shape a dependent has while its blocker is open."""
    row = {
        "id": "asp-777", "title": "Dependents", "status": "active", "priority": "LOW",
        "archived": False,
        "goals": [{"id": DEP, "title": "Needs the blocker's unit", "status": "blocked",
                   "blocked_by": [BLOCKER], "blocked_since": "2026-12-01T00:00:00",
                   "recurring": False}],
        "progress": {"completed_goals": 0, "total_goals": 1},
    }
    with (project_root / "world" / "aspirations.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


def _stored(project_root, gid):
    live = project_root / "world" / "aspirations.jsonl"
    for line in live.read_text(encoding="utf-8").splitlines():
        if line.strip():
            for g in json.loads(line).get("goals", []):
                if g.get("id") == gid:
                    return g
    raise AssertionError(f"{gid} is not in the tmp world")


def _holds(body):
    return [w for w in (body.get("warnings") or []) if "delivery-hold" in w]


def _wrapper(project_root, *args):
    """The real aspirations-update-goal.sh, which the close runs to flip a goal to completed.
    RT_DIR points it at the fixture daemon."""
    env = os.environ.copy()
    env.update({"MIND_AGENT": "alpha", "MSYS_NO_PATHCONV": "1",
                "RT_DIR": str(project_root / "mind_api" / "state")})
    proc = subprocess.run([shutil.which("bash") or "bash", UPDATE_WRAPPER.as_posix(), *args],
                          env=env, capture_output=True, text=True, check=False)
    return proc.returncode, proc.stdout + proc.stderr


@pytest.fixture
def unit(running_daemon, monkeypatch):
    """A blocker goal open on a live daemon, one dependent blocked by it, and a git checkout in
    which the blocker's own commit has not reached origin/main. The uncommitted-work and
    completion-artifact gates inspect the real repo, so they are forced to pass and the gate under
    test runs for real (the device the deferred-outcomes tests use)."""
    from mind_api.src.endpoints import aspirations_write as aw
    monkeypatch.setattr(aw, "_uncommitted_work_eval",
                        lambda **kw: {"would_block": False, "dirty_framework_files": []})
    monkeypatch.setattr(aw, "_completion_artifact_eval",
                        lambda **kw: {"would_block": False, "missing_artifacts": [], "near_misses": {},
                                      "checked_paths": 0, "goal_id": kw.get("goal_id"),
                                      "override_applied": None, "skipped_reason": None})
    project_root, port = running_daemon
    landed, own = _make_repo(project_root)
    _seed_dependent(project_root)
    _add_goal(port, BLOCKER, "The blocker unit")
    return SimpleNamespace(root=project_root, port=port, landed=landed, own=own)


def _close(unit, sha=None):
    value = "completed" if sha is None else {"value": "completed", "commit_sha": sha}
    code, body = _update_goal(unit.port, "status", value)
    return code, json.loads(body)


def _assert_held(unit, body):
    held = _holds(body)
    assert len(held) == 1 and DEP in held[0] and BLOCKER in held[0], body.get("warnings")
    dep = _stored(unit.root, DEP)
    assert dep["blocked_by"] == [BLOCKER], dep
    assert dep["status"] == "blocked" and dep["blocked_since"] == "2026-12-01T00:00:00", dep


def _assert_released(unit, body):
    assert _holds(body) == [], body.get("warnings")
    dep = _stored(unit.root, DEP)
    assert dep["blocked_by"] == [] and dep["blocked_since"] is None and dep["status"] == "pending", dep


# --- the real call path: a close that carries the unit's sha --------------------------------

def test_a_close_that_registers_an_unlanded_sha_keeps_the_dependent_blocked(unit):
    code, body = _close(unit, unit.own)
    assert code == 200, body
    _assert_held(unit, body)
    blocker = _stored(unit.root, BLOCKER)
    assert blocker["status"] == "completed" and blocker["commit_sha"] == unit.own, blocker


def test_the_same_close_with_no_registered_sha_releases_the_dependent(unit):
    """The control: nothing differs from the close above except the sha, so the hold comes from
    the sha and from nothing else on the box."""
    code, body = _close(unit)
    assert code == 200, body
    _assert_released(unit, body)
    assert "commit_sha" not in _stored(unit.root, BLOCKER)


def test_the_sha_is_registered_lower_cased_as_given_in_any_case(unit):
    code, body = _close(unit, unit.own.upper())
    assert code == 200, body
    _assert_held(unit, body)
    assert _stored(unit.root, BLOCKER)["commit_sha"] == unit.own


@pytest.mark.parametrize("where", ["a local branch", "a worker ref"])
def test_a_sha_that_is_on_no_remote_branch_holds_whichever_ref_carries_it(unit, where):
    """The git verdicts that hold: STRANDED_LOCAL_ONLY, and STRANDED_WORKER_REF, which is the
    shape a worker's commit has once the carrier push has run and nothing has consumed it."""
    if where == "a worker ref":
        _git(unit.root, "update-ref", "refs/workers/alpha/sid-1", unit.own)
        _git(unit.root, "update-ref", "refs/heads/trunk", unit.landed)  # no branch holds it now
    code, body = _close(unit, unit.own)
    assert code == 200, body
    _assert_held(unit, body)


@pytest.mark.parametrize("which", ["reached origin/main", "unknown to the checkout"])
def test_a_sha_that_is_delivered_or_unreadable_releases(unit, which):
    """DELIVERED releases, and so does every case the gate cannot judge: it fails open."""
    sha = unit.landed if which == "reached origin/main" else UNKNOWN_SHA
    code, body = _close(unit, sha)
    assert code == 200, body
    _assert_released(unit, body)
    assert _stored(unit.root, BLOCKER)["commit_sha"] == sha


def test_a_sha_registered_by_an_earlier_field_write_holds_on_a_plain_close(unit):
    """Defect 2 on its own: no companion rides this close, so only the daemon cascade's own gate
    can hold the dependent."""
    code, body = _update_goal(unit.port, "commit_sha", unit.own)
    assert code == 200, body
    code, body = _close(unit)
    assert code == 200, body
    _assert_held(unit, body)


def test_a_close_that_is_not_terminal_runs_no_cascade_and_no_probe(unit, monkeypatch):
    calls = []
    monkeypatch.setattr(dg, "_load_prober", lambda script_dir=None: calls.append("loaded"))
    code, body = _update_goal(unit.port, "status", "in-progress")
    assert code == 200, body
    assert calls == [] and _stored(unit.root, DEP)["blocked_by"] == [BLOCKER]


# --- how the daemon asks --------------------------------------------------------------------

class _Prober:
    def __init__(self, verdict="STRANDED_WORKER_REF"):
        self.verdict, self.calls = verdict, []

    def triage(self, repo, sha, target_ref="origin/main", **kw):
        self.calls.append((repo, sha, target_ref, kw))
        return {"verdict": self.verdict, "reason": "only on a worker ref"}


def test_the_daemon_asks_about_its_own_checkout_and_never_fetches(unit, monkeypatch):
    """It asks inside the goal store's write lock, and the prober's fetch can run for minutes."""
    prober = _Prober()
    monkeypatch.setattr(dg, "_load_prober", lambda script_dir=None: prober)
    code, body = _close(unit, unit.own)
    assert code == 200, body
    assert len(prober.calls) == 1, prober.calls
    repo, sha, target_ref, kw = prober.calls[0]
    assert Path(repo).resolve() == unit.root.resolve()
    assert (sha, target_ref, kw) == (unit.own, "origin/main", {"do_fetch": False})
    assert "only on a worker ref" in _holds(body)[0]


@pytest.mark.parametrize("verdict", ["LANDED", "INCONCLUSIVE", "ABSENT", "SOMETHING_NEW"])
def test_every_verdict_but_a_definitive_stranding_releases(unit, monkeypatch, verdict):
    monkeypatch.setattr(dg, "_load_prober", lambda script_dir=None: _Prober(verdict))
    code, body = _close(unit, unit.own)
    assert code == 200, body
    _assert_released(unit, body)


def test_a_prober_that_raises_releases_the_dependent(unit, monkeypatch):
    class Raises:
        def triage(self, *a, **kw):
            raise RuntimeError("git went away")
    monkeypatch.setattr(dg, "_load_prober", lambda script_dir=None: Raises())
    code, body = _close(unit, unit.own)
    assert code == 200, body
    _assert_released(unit, body)


# --- a companion the daemon cannot carry is refused, and nothing is written ------------------

@pytest.mark.parametrize("value", [
    {"value": "completed", "commit_sha": "zzzzzzz"},
    {"value": "completed", "commit_sha": "abcdef"},
    {"value": "completed", "commit_sha": "a" * 65},
    {"value": "completed", "commit_sha": 12345678},
    {"value": "skipped", "commit_sha": UNKNOWN_SHA},
])
def test_a_malformed_or_misplaced_sha_companion_is_refused_and_writes_nothing(unit, value):
    code, body = _post(unit.port, "/v1/aspirations/update-goal",
                       {"id": BLOCKER, "field": "status", "source": "world"},
                       json.dumps(value).encode("utf-8"))
    assert code == 400 and json.loads(body)["error"] == "invalid_companion", body
    blocker = _stored(unit.root, BLOCKER)
    assert blocker["status"] == "pending" and "commit_sha" not in blocker, blocker
    assert _stored(unit.root, DEP)["blocked_by"] == [BLOCKER]


# --- the real wrapper -----------------------------------------------------------------------

def test_the_real_wrapper_carries_the_sha_and_the_hold_reaches_its_caller(unit):
    rc, out = _wrapper(unit.root, "--source", "world", "--commit-sha", unit.own,
                       BLOCKER, "status", "completed")
    assert rc == 0, out
    assert f"delivery-hold: {DEP} keeps blocked_by {BLOCKER}" in out, out
    assert _stored(unit.root, DEP)["blocked_by"] == [BLOCKER]
    assert _stored(unit.root, BLOCKER)["commit_sha"] == unit.own


def test_the_real_wrapper_without_the_flag_releases_as_before(unit):
    rc, out = _wrapper(unit.root, "--source", "world", BLOCKER, "status", "completed")
    assert rc == 0, out
    assert "delivery-hold" not in out, out
    assert _stored(unit.root, DEP)["blocked_by"] == []


@pytest.mark.parametrize("args,rc", [
    (("--commit-sha", "zzz", BLOCKER, "status", "completed"), 2),
    (("--commit-sha", "abc", BLOCKER, "status", "completed"), 2),
    (("--commit-sha", "", BLOCKER, "status", "completed"), 2),
    (("--commit-sha", UNKNOWN_SHA, BLOCKER, "status", "skipped"), 1),
    (("--commit-sha", UNKNOWN_SHA, BLOCKER, "priority", "HIGH"), 1),
])
def test_the_real_wrapper_refuses_a_sha_it_cannot_carry_and_writes_nothing(unit, args, rc):
    got, out = _wrapper(unit.root, "--source", "world", *args)
    assert got == rc, out
    blocker = _stored(unit.root, BLOCKER)
    assert blocker["status"] == "pending" and "commit_sha" not in blocker, blocker
    assert _stored(unit.root, DEP)["blocked_by"] == [BLOCKER]


# --- both twins, and the callers that pass no repository -------------------------------------

def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _daemon_twin():
    from mind_api.src.endpoints import aspirations_write as aw
    return lambda items, ids: aw._clear_stale_blockers_inline(items, ids, repo=REPO_ROOT, warnings=[])


def _cli_twin():
    mod = _load(SCRIPTS / "aspirations.py", "_g378_cli")
    return lambda items, ids: mod._clear_stale_blockers(items, ids)


TWINS = pytest.mark.parametrize(
    "twin", [pytest.param(_daemon_twin, id="daemon"), pytest.param(_cli_twin, id="cli")])


def _items():
    return [{"id": "asp-1", "goals": [
        {"id": BLOCKER, "status": "completed", "commit_sha": UNKNOWN_SHA},
        {"id": DEP, "status": "blocked", "blocked_by": [BLOCKER],
         "blocked_since": "2026-12-01T00:00:00"}]}]


@TWINS
@pytest.mark.parametrize("verdict,held", [
    ("STRANDED_WORKER_REF", True), ("STRANDED_REMOTE_BRANCH", True), ("STRANDED_LOCAL_ONLY", True),
    ("LANDED", False), ("INCONCLUSIVE", False), ("ABSENT", False),
])
def test_both_twins_give_the_same_answer_for_every_verdict(twin, verdict, held, monkeypatch):
    monkeypatch.setattr(dg, "_load_prober", lambda script_dir=None: _Prober(verdict))
    items = _items()
    twin()(items, {BLOCKER})
    dep = items[0]["goals"][1]
    if held:
        assert (dep["blocked_by"], dep["status"], dep["blocked_since"]) == (
            [BLOCKER], "blocked", "2026-12-01T00:00:00")
    else:
        assert (dep["blocked_by"], dep["status"], dep["blocked_since"]) == ([], "pending", None)


def test_a_caller_that_names_no_repository_releases_on_status_alone_and_asks_nobody(monkeypatch):
    """The archive sweeps and complete-by never carried a gate; they keep releasing on status."""
    from mind_api.src.endpoints import aspirations_write as aw
    prober = _Prober("STRANDED_WORKER_REF")
    monkeypatch.setattr(dg, "_load_prober", lambda script_dir=None: prober)
    items = _items()
    aw._clear_stale_blockers_inline(items, {BLOCKER})
    assert items[0]["goals"][1]["blocked_by"] == [] and prober.calls == []
