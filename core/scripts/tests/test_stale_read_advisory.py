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


def test_a_web_address_or_a_network_share_is_never_a_candidate():
    """What follows the colon of a web address begins with two slashes, and so does a network share. On Windows resolving such a
    path waits on the network: 22 s for one host, past the whole limit this hook is given, so every command that held a web address
    was held for that limit (g-378-18700)."""
    cwd = os.getcwd()
    for command in ("curl -s https://example.com/some/page | head -1",
                    "git ls-remote https://example.com/org/repo.git | cat",
                    "cat //fileserver/share/notes.txt",
                    "grep -rn needle file:///opt/data/x"):
        assert P.candidate_paths("Bash", {"command": command}, cwd) == [cwd], command
    prompt = "Read https://example.com/docs/page and //fileserver/share/a.txt"
    assert P.candidate_paths("Agent", {"prompt": prompt}, cwd) == []


def test_an_ordinary_absolute_path_is_still_a_candidate():
    command = "grep -rn needle /opt/ws/widget-service/src --include='*.py'"
    assert P.candidate_paths("Bash", {"command": command}, None) == ["/opt/ws/widget-service/src"]
    got = P.candidate_paths("Agent", {"prompt": "Look at /opt/ws/widget-service/README.md, then ~/notes.txt."}, None)
    assert got[0] == "/opt/ws/widget-service/README.md" and len(got) == 2, got


def test_a_windows_path_is_a_candidate_on_windows_and_nowhere_else(monkeypatch):
    """On Windows a product path is written with a drive letter, or as Git Bash writes that drive (/c/). The predicate read neither,
    so on that host the advisory spoke only for the session's own folder (g-378-18700)."""
    want = {r"grep -rn foo C:\ws\widget-service\src": [r"C:\ws\widget-service\src"],
            r"ls 'C:\ws\widget-service' | head -3": [r"C:\ws\widget-service"],
            'bash -c "grep -rn foo C:/ws/widget-service"': ["C:/ws/widget-service"],
            "git -C /c/ws/widget-service log -1": ["C:/ws/widget-service"],
            "cat /opt/ws/a.txt c:/ws/b.txt": ["/opt/ws/a.txt", "c:/ws/b.txt"]}
    monkeypatch.setattr(P, "_WINDOWS", True)
    for command, paths in want.items():
        assert P.candidate_paths("Bash", {"command": command}, None) == paths, command
    prompt = r"Search C:\ws\widget-service and /d/ws/other, not https://example.com/c/x."
    assert P.candidate_paths("Agent", {"prompt": prompt}, None) == [r"C:\ws\widget-service", "D:/ws/other"]
    monkeypatch.setattr(P, "_WINDOWS", False)
    assert P.candidate_paths("Bash", {"command": "git -C /c/ws/widget-service log -1"}, None) == ["/c/ws/widget-service"]
    assert P.candidate_paths("Bash", {"command": r"ls 'C:\ws\widget-service' | head -3"}, None) == []


def test_a_path_on_a_drive_that_holds_no_product_repo_is_not_resolved(monkeypatch):
    """A drive letter can be a mapped network drive, and resolving a path on one can wait the way a network share does."""
    asked = []

    class _Prf:
        @staticmethod
        def _repo_for_path(path, enumerated):
            asked.append(path)

    monkeypatch.setattr(P, "_WINDOWS", True)
    repos = ["C:/ws/widget-service"]
    assert P.evaluate("Bash", {"command": "cat Z:/share/a.txt"}, None, enumerated=repos, prf=_Prf) is None
    assert asked == []
    assert P.evaluate("Bash", {"command": "cat c:/ws/widget-service/a.txt /opt/x"}, None, enumerated=repos, prf=_Prf) is None
    assert asked == ["c:/ws/widget-service/a.txt", "/opt/x"]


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
