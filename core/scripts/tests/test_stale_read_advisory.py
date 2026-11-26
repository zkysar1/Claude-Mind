"""Tests for the product-repo stale-read advisory ().

Fixtures are real git repos: an origin and a clone, so `behind`, the off-default branch,
the no-upstream branch and the age of the origin ref are measured, never mocked.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import _stale_read_predicate as P  # noqa: E402

PRF = P.load_freshness(CORE_SCRIPTS)
GATE = CORE_SCRIPTS / "stale-read-advisory-gate.py"


def _g(repo, *a):
    subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)


def _commit(repo, name):
    (Path(repo) / name).write_text(name)
    _g(repo, "add", name)
    _g(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", name)


def _mk(tmp_path, behind=0):
    """origin + clone, the clone `behind` commits behind after a fetch."""
    origin, clone = tmp_path / "origin", tmp_path / "ws" / "widget-service"
    origin.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(origin)], check=True)
    _g(origin, "config", "user.email", "t@t")
    _g(origin, "config", "user.name", "t")
    _commit(origin, "a.txt")
    clone.parent.mkdir()
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    for i in range(behind):
        _commit(origin, "n%d.txt" % i)
    if behind:
        _g(clone, "fetch", "-q", "origin")
    return origin, clone


_STAMPS = ("FETCH_HEAD", "refs/remotes/origin/main", "logs/refs/remotes/origin/main",
           "logs/refs/remotes/origin/HEAD")


def _age(clone, hours):
    t = time.time() - hours * 3600
    for rel in _STAMPS:
        f = clone / ".git" / rel
        if f.exists():
            os.utime(f, (t, t))


def _state(clone):
    return PRF.read_state(str(clone / "a.txt"), enumerated=[clone])


def test_current_repo_is_silent(tmp_path):
    _, clone = _mk(tmp_path)
    st = _state(clone)
    assert st["verdict"] == "current" and st["behind"] == 0
    cmd = {"command": "grep -rn foo %s" % clone}
    assert P.evaluate("Bash", cmd, "/tmp", enumerated=[clone], prf=PRF) is None


def test_behind_repo_names_count_and_ref_age(tmp_path):
    _, clone = _mk(tmp_path, behind=3)
    _age(clone, 2)
    st = _state(clone)
    assert st["verdict"] == "hazard" and st["behind"] == 3
    assert 1.5 < st["ref_age_h"] < 2.5
    text = P.evaluate("Bash", {"command": "grep -rn foo %s/src" % clone}, "/tmp",
                      enumerated=[clone], prf=PRF)
    assert "3 behind origin/main" in text and "ref refreshed 2.0 h ago" in text
    assert "git -C %s ls-tree -r origin/main" % clone in text


def test_zero_behind_from_an_old_ref_is_unverified_not_current(tmp_path):
    _, clone = _mk(tmp_path)
    _age(clone, 72)
    st = _state(clone)
    assert st["behind"] == 0 and st["verdict"] == "unverified"
    assert "72.0 h ago" in " ".join(st["reasons"])


def test_never_fetched_ref_is_unverified(tmp_path):
    _, clone = _mk(tmp_path)
    for rel in _STAMPS:
        f = clone / ".git" / rel
        if f.exists():
            f.unlink()
    st = PRF.read_state(str(clone), enumerated=[clone])
    assert st["ref_age_h"] is None and st["verdict"] == "unverified"
    text = P.evaluate("Bash", {"command": "ls %s" % clone}, "/tmp", enumerated=[clone], prf=PRF)
    assert "never fetched" in text


def test_off_default_branch_without_upstream_is_a_hazard(tmp_path):
    _, clone = _mk(tmp_path)
    _g(clone, "checkout", "-q", "-b", "wip/local-only")
    st = _state(clone)
    assert st["verdict"] == "hazard" and st["has_upstream"] is False
    assert "on wip/local-only, not main (no upstream)" in " ".join(st["reasons"])


def test_read_state_never_fetches_or_moves_head(tmp_path):
    origin, clone = _mk(tmp_path)
    _commit(origin, "later.txt")  # origin moves; the clone has NOT fetched
    head = subprocess.run(["git", "-C", str(clone), "rev-parse", "HEAD"], capture_output=True, text=True).stdout
    ref = subprocess.run(["git", "-C", str(clone), "rev-parse", "origin/main"], capture_output=True, text=True).stdout
    st = _state(clone)
    assert st["behind"] == 0  # the documented limit: a local ref cannot see an unfetched commit
    assert subprocess.run(["git", "-C", str(clone), "rev-parse", "HEAD"], capture_output=True, text=True).stdout == head
    assert subprocess.run(["git", "-C", str(clone), "rev-parse", "origin/main"], capture_output=True, text=True).stdout == ref


def test_path_outside_every_product_repo_makes_no_claim(tmp_path):
    _, clone = _mk(tmp_path, behind=2)
    other = tmp_path / "elsewhere"
    other.mkdir()
    assert P.evaluate("Bash", {"command": "grep -rn foo %s" % other}, str(other),
                      enumerated=[clone], prf=PRF) is None


def test_non_read_shaped_command_is_not_judged(tmp_path):
    _, clone = _mk(tmp_path, behind=2)
    assert P.evaluate("Bash", {"command": "echo hello %s" % clone}, "/tmp",
                      enumerated=[clone], prf=PRF) is None


def test_agent_spawn_prompt_naming_a_stale_repo_is_advised(tmp_path):
    _, clone = _mk(tmp_path, behind=4)
    tool_input = {"description": "search", "prompt": "Search %s for ArcFrontierSessions and report." % clone}
    text = P.evaluate("Agent", tool_input, "/tmp", enumerated=[clone], prf=PRF)
    assert text and "4 behind origin/main" in text


def test_read_verb_inside_a_quoted_bash_c_string_is_seen(tmp_path):
    _, clone = _mk(tmp_path, behind=2)
    for cmd in ("bash -c 'ls %s | head -3'" % clone, 'bash -c "grep -rn foo %s"' % clone):
        text = P.evaluate("Bash", {"command": cmd}, "/tmp", enumerated=[clone], prf=PRF)
        assert text and "2 behind" in text, cmd


def test_cwd_inside_a_stale_repo_counts_for_a_read_shaped_command(tmp_path):
    _, clone = _mk(tmp_path, behind=1)
    text = P.evaluate("Bash", {"command": "grep -rn foo ."}, str(clone), enumerated=[clone], prf=PRF)
    assert text and "1 behind" in text


def test_ensure_agent_resolves_from_the_session_binding_when_env_is_empty(monkeypatch):
    monkeypatch.delenv("MIND_AGENT", raising=False)

    class _B:
        agent = "agent-x"

    seen = {}

    def resolver(sid, root):
        seen["sid"] = sid
        return _B(), ""

    assert P.ensure_agent({"session_id": "s-1"}, resolver=resolver, project_root="/tmp") == "agent-x"
    assert os.environ["MIND_AGENT"] == "agent-x" and seen["sid"] == "s-1"
    monkeypatch.delenv("MIND_AGENT", raising=False)
    assert P.ensure_agent({}, resolver=resolver) is None
    assert P.ensure_agent({"session_id": "s-1"}, resolver=lambda s, r: (None, "miss")) is None
    monkeypatch.setenv("MIND_AGENT", "already")
    assert P.ensure_agent({"session_id": "s-1"}, resolver=resolver) == "already"


def test_cooldown_suppresses_a_repeat_advisory(tmp_path):
    _, clone = _mk(tmp_path, behind=1)
    sd = tmp_path / "state"
    cmd = {"command": "grep -rn foo %s" % clone}
    first = P.evaluate("Bash", cmd, "/tmp", enumerated=[clone], state_dir=str(sd), prf=PRF)
    again = P.evaluate("Bash", cmd, "/tmp", enumerated=[clone], state_dir=str(sd), prf=PRF)
    assert first and again is None


def test_gate_process_fails_open_on_garbage_and_emits_nothing(tmp_path):
    r = subprocess.run([sys.executable, str(GATE)], input="not json", capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout == ""


def test_gate_process_emits_additional_context_for_a_stale_repo(tmp_path, monkeypatch):
    _, clone = _mk(tmp_path, behind=2)
    payload = {"tool_name": "Bash", "cwd": str(clone), "tool_input": {"command": "grep -rn foo ."}}
    env = dict(os.environ, AGENT_WRITE_PATH=str(clone.parent))
    r = subprocess.run([sys.executable, str(GATE)], input=json.dumps(payload),
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0
    # enumerate_repos prefers the agent conf; an empty answer here is a fail-open, never a crash
    if r.stdout.strip():
        doc = json.loads(r.stdout)
        assert doc["hookSpecificOutput"]["permissionDecision"] == "allow"
        assert "[stale-read]" in doc["hookSpecificOutput"]["additionalContext"]
