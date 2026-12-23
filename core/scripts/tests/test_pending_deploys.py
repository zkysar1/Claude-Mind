"""test_pending_deploys.py — -a (pending-deploys hard gate, CAPTURE).

Verifies the two SG-a artifacts:
  - core/scripts/pending-deploys.py — session-local tracker (add/dedup/list/
    has-pending/clear/resolve), fail-open.
  - core/scripts/deploy-detect-hook.sh — PostToolUse[Bash] hook that registers a
    deploy-verification obligation on a real 'git push' and NOTHING else.

The hook tests mirror test_bash_edit_record.py: a temp repo whose core/scripts
holds the real hook + pending-deploys.py + _paths.sh + a .python-shim (execing
sys.executable, NOT `py -3` — the g-115-1836 mutual-recursion trap), plus a
SEPARATE temp product git repo (with a commit + origin remote) to push from.

Detection BIASES TOWARD PRECISION: a false-positive obligation for an unpushed
sha can never be resolved by deploy-verify (no CI runs -> unverified forever),
so 'git stash push', 'git push --dry-run', 'echo push', and non-push commands
must all register NOTHING.
"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
TRACKER = CORE_SCRIPTS / "pending-deploys.py"
HOOK = CORE_SCRIPTS / "deploy-detect-hook.sh"

PROJECT_TMP = SCRIPT_DIR / "_tmp_pending_deploys_test"

_FRAMEWORK_ENV_PREFIXES = (
    "MIND_", "WORLD_", "META_", "STORAGE_", "FILEOPS_", "RT_",
    "RUNTIME_", "AGENTS_", "MACHINE_", "OWNERSHIP_", "ENVIRONMENT_", "MIND_",
    "BODY_",  # : BODY_WM_PATH is the FIRST branch of wm_path()
)

sys.path.insert(0, str(SCRIPT_DIR))
from _bash_helpers import BASH as GIT_BASH  # noqa: E402


def _hermetic_env(**overrides) -> dict:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(_FRAMEWORK_ENV_PREFIXES) and k != "PROJECT_ROOT"}
    env["STORAGE_BACKEND"] = "local"
    env.update(overrides)
    return env


def _to_bash_path(p) -> str:
    s = str(p).replace("\\", "/")
    if len(s) >= 2 and s[1] == ":":
        s = "/" + s[0].lower() + s[2:]
    return s


# ── Tracker tests (pure, via --store) ──────────────────────────────────────

def _tracker(store, *args, env=None):
    e = dict(os.environ)
    e["STORAGE_BACKEND"] = "local"
    if env:
        e.update(env)
    return subprocess.run([sys.executable, str(TRACKER), "--store", str(store), *args],
                          capture_output=True, text=True, timeout=30, env=e)


def test_tracker_add_list_dedup():
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        sha = "a" * 40
        _tracker(store, "add", "--repo", "o/r1", "--sha", sha, "--goal-id", "g-1", "--dir", "/d1")
        _tracker(store, "add", "--repo", "o/r1", "--sha", sha, "--goal-id", "g-1", "--dir", "/d1")  # dup
        _tracker(store, "add", "--repo", "o/r2", "--sha", "b" * 40, "--goal-id", "g-2", "--dir", "/d2")
        out = json.loads(_tracker(store, "list", "--json").stdout)
        assert len(out) == 2, f"dedup failed: {out}"
        assert {e["repo"] for e in out} == {"o/r1", "o/r2"}


def test_tracker_list_by_goal_and_has_pending():
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        _tracker(store, "add", "--repo", "o/r1", "--sha", "a" * 40, "--goal-id", "g-1", "--dir", "/d")
        _tracker(store, "add", "--repo", "o/r2", "--sha", "b" * 40, "--goal-id", "g-2", "--dir", "/d")
        one = json.loads(_tracker(store, "list", "--goal-id", "g-1", "--json").stdout)
        assert len(one) == 1 and one[0]["goal_id"] == "g-1"
        assert _tracker(store, "has-pending").returncode == 0            # any pending
        assert _tracker(store, "has-pending", "--goal-id", "g-1").returncode == 0
        assert _tracker(store, "has-pending", "--goal-id", "g-nope").returncode == 1  # none


def test_tracker_clear():
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        sha = "a" * 40
        _tracker(store, "add", "--repo", "o/r1", "--sha", sha, "--goal-id", "g-1", "--dir", "/d")
        _tracker(store, "add", "--repo", "o/r2", "--sha", "b" * 40, "--goal-id", "g-2", "--dir", "/d")
        res = json.loads(_tracker(store, "clear", "--repo", "o/r1", "--sha", sha).stdout)
        assert res["cleared"] == 1 and res["remaining"] == 1
        out = json.loads(_tracker(store, "list", "--json").stdout)
        assert [e["repo"] for e in out] == ["o/r2"]


def test_tracker_fail_open_no_agent():
    """No --store and no agent -> add is a silent no-op (exit 0), never raises."""
    env = {k: v for k, v in os.environ.items() if k != "MIND_AGENT"}
    env["STORAGE_BACKEND"] = "local"
    r = subprocess.run([sys.executable, str(TRACKER), "add", "--repo", "o/r", "--sha", "a" * 40],
                       capture_output=True, text=True, timeout=30, env=env)
    assert r.returncode == 0


def test_tracker_missing_store_lists_empty():
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "does-not-exist.yaml"
        assert json.loads(_tracker(store, "list", "--json").stdout) == []
        assert _tracker(store, "has-pending").returncode == 1


# ── Hook tests (subprocess, temp mind repo + temp product git repo) ─────────

STAND_IN_SCRIPTS = ("deploy-detect-hook.sh", "pending-deploys.py", "_paths.sh",
                    "_repo_slug.sh", "_executing_goal.py", "_team_state.py",
                    "_runtime_bash.py", "_yaml_load.py")

# Scripts a copy names that the stand-in project leaves out ON PURPOSE. Copying the whole
# folder would let these tests resolve the real agent folders and the real store.
LEFT_OUT_ON_PURPOSE = {
    "_paths.py": "path resolution: would resolve the real agent folders (guard-708)",
    "storage_backend.py": "storage layer: would reach the real store (guard-2534)",
    "owncloud_backend.py": "storage layer: would reach the real store (guard-2534)",
    "_fileops.py": "store write path over the storage layer (guard-2534)",
}

_SHELL_CALL = re.compile(
    r"""(?:^|[;&|({]|\bthen\b|\bdo\b|\belse\b)\s*(?:\.|source|bash|python3?)\s+"""
    r"""["']?[^\s"']*?([\w-][\w.-]*\.(?:sh|py))\b""")
_PY_IMPORT = re.compile(r"^\s*(?:from\s+(\w+)\s+import\b|import\s+(\w+))")


def _script_references(name: str) -> set:
    """Scripts of core/scripts that `name` sources, runs or imports."""
    text = (CORE_SCRIPTS / name).read_text(encoding="utf-8")
    found = set()
    if name.endswith(".py"):
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Import):
                found.update(a.name + ".py" for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                found.add(node.module + ".py")
    else:
        for line in text.splitlines():
            if line.lstrip().startswith("#"):
                continue
            found.update(_SHELL_CALL.findall(line))
            imported = _PY_IMPORT.match(line)  # python inside a heredoc
            if imported:
                found.add((imported.group(1) or imported.group(2)) + ".py")
    return {r for r in found if r != name and (CORE_SCRIPTS / r).is_file()}


def test_the_stand_in_project_holds_every_script_its_copies_name():
    """A script missing from the copy list shows as a missing EFFECT, because the hook's
    dependencies fail open (rb-11268). Name the missing file here instead (g-378-19155)."""
    missing = {
        ref: name
        for name in STAND_IN_SCRIPTS
        for ref in _script_references(name)
        if ref not in STAND_IN_SCRIPTS and ref not in LEFT_OUT_ON_PURPOSE
    }
    if HOOK.name not in STAND_IN_SCRIPTS:  # no copy names it: the tests run it directly
        missing[HOOK.name] = "_run_hook"
    assert not missing, (
        "not copied into the stand-in project (add to STAND_IN_SCRIPTS, or to "
        "LEFT_OUT_ON_PURPOSE with a reason): "
        + ", ".join(f"{ref} (named by {name})" for ref, name in sorted(missing.items())))


def _setup_mind_repo(tmp: Path, agent="zeta") -> Path:
    repo = tmp / "repo"
    (repo / "agents" / agent / "session").mkdir(parents=True)
    (repo / "agents" / agent / "self.md").write_text(f"# {agent}\n")
    (repo / "agents" / agent / "local-paths.conf").write_text("WORLD_PATH=\nMETA_PATH=\n")
    core_scripts = repo / "core" / "scripts"
    core_scripts.mkdir(parents=True)
    (repo / ".claude").mkdir()
    # _repo_slug.sh is a REAL dependency of deploy-detect-hook.sh ().
    # Omitting it does not fail loudly: the hook sources it `|| exit 0` by its
    # fail-open contract (guard-141), so the whole fixture just silently stops
    # registering obligations and every assertion reads "no obligation" (guard-4420).
    # _executing_goal.py + _team_state.py () are the same kind: the goal id
    # resolver imports them inside a try/except, so omitting them reads as an EMPTY
    # goal_id, which is also the correct answer for a session with no claim row.
    # _runtime_bash.py: run_gh() starts a GH_BIN that is a shell script through it on Windows,
    # and without it every gh call there is "gh-error": nothing registers.
    # _yaml_load.py is _team_state.py's own import (), so its absence reads the same.
    for fname in STAND_IN_SCRIPTS:
        dst = core_scripts / fname
        dst.write_bytes((CORE_SCRIPTS / fname).read_bytes())
        dst.chmod(0o755)
    shim_dir = core_scripts / ".python-shim"
    shim_dir.mkdir()
    for name in ("python3", "python"):
        s = shim_dir / name
        s.write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" "$@"\n')
        s.chmod(0o755)
    return repo


def _setup_product_repo(tmp: Path, remote="https://github.com/owner/prod.git") -> Path:
    prod = tmp / "prod"
    prod.mkdir()
    env = _hermetic_env(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    for cmd in (["git", "init", "-q"], ["git", "config", "user.email", "t@t"],
                ["git", "config", "user.name", "t"], ["git", "remote", "add", "origin", remote]):
        subprocess.run(cmd, cwd=prod, env=env, capture_output=True, timeout=30)
    (prod / "f.txt").write_text("x\n")
    subprocess.run(["git", "add", "."], cwd=prod, env=env, capture_output=True, timeout=30)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=prod, env=env, capture_output=True, timeout=30)
    return prod


def _seed_diary(repo: Path, agent: str, goal_id: str):
    diary = repo / "agents" / agent / "session" / "execution-diary.jsonl"
    diary.write_text(json.dumps({"entry_type": "phase_start", "phase": "phase-4-execute",
                                 "timestamp": "2026-07-19T14:00:00", "goal_id": goal_id}) + "\n")


def _seed_in_flight(repo: Path, agent: str, sid: str, goal_id: str):
    """The claim row the hook reads: team-state agent_status.<agent>.in_flight_bodies.<sid>
    (g-115-6090). The world is the temp repo's own world/, reached through local-paths.conf
    the way the hook resolves it in production, so the live team-state is never touched."""
    import yaml
    world = repo / "world"
    world.mkdir(exist_ok=True)
    (repo / "agents" / agent / "local-paths.conf").write_text(
        f"WORLD_PATH={_to_bash_path(world)}\nMETA_PATH=\n")
    state_file = world / "team-state.yaml"
    state = (yaml.safe_load(state_file.read_text()) if state_file.exists() else None) or {}
    bodies = state.setdefault("agent_status", {}).setdefault(agent, {}).setdefault("in_flight_bodies", {})
    bodies[sid] = {"goal_id": goal_id}
    state_file.write_text(yaml.safe_dump(state))


def _run_hook(repo: Path, payload: str, **env_overrides):
    return subprocess.run([GIT_BASH, _to_bash_path(repo / "core" / "scripts" / "deploy-detect-hook.sh")],
                          input=payload, capture_output=True, text=True, timeout=30,
                          env=_hermetic_env(**env_overrides))


def _pd_store(repo: Path, agent="zeta") -> Path:
    return repo / "agents" / agent / "session" / "pending-deploys.yaml"


def _payload(command: str, prod: Path, sid="") -> str:
    return json.dumps({"session_id": sid, "tool_input": {"command": command},
                       "cwd": _to_bash_path(prod)})


def _prod_head(prod: Path) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=prod, capture_output=True,
                          text=True, timeout=30).stdout.strip()


def test_hook_registers_on_git_push():
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_mind_repo(Path(td))
        prod = _setup_product_repo(Path(td))
        _seed_in_flight(repo, "zeta", "sess-push-1", "g-115-2688-a")
        r = _run_hook(repo, _payload(f"git -C {_to_bash_path(prod)} push origin main", prod,
                                     sid="sess-push-1"),
                      MIND_AGENT="zeta")
        assert r.returncode == 0, f"crashed: {r.stderr!r}"
        store = _pd_store(repo)
        assert store.exists(), f"no obligation registered; stderr={r.stderr!r}"
        import yaml
        entries = yaml.safe_load(store.read_text())
        assert len(entries) == 1
        e = entries[0]
        assert e["repo"] == "owner/prod", f"repo parse wrong: {e}"
        assert e["sha"] == _prod_head(prod), f"sha not captured at push time: {e}"
        assert e["goal_id"] == "g-115-2688-a", f"goal_id not from the session's claim row: {e}"


def test_hook_does_not_inherit_a_closed_goal_from_the_diary():
    """: the hook took the goal id from the LAST phase-4-execute row of the agent-wide
    execution diary, so a session that never wrote one inherited whichever goal ran last (a closed
    one, or another Body's) and the per-goal verify gate (SG-b) gated the wrong goal. The id is now
    the session's own claim row (team-state in_flight_bodies.<sid>); no row is an EMPTY goal_id.

    Matched pair on one fixture shape. The diary's newest phase-4-execute row names a closed goal
    and follows a torn line (bytes e2 80, the g-115-12214 shape), and a sibling Body holds a claim
    row of its own: with no row for THIS session the obligation must stay untagged. With the
    session's row added it must name exactly that goal. The pair is the positive control — a
    resolver that silently failed to import in the fixture would also read as untagged (guard-4420).
    Ids are decomposition-child shaped, the longest legal form (guard-2414).
    """
    import pytest
    import yaml
    PROJECT_TMP.mkdir(exist_ok=True)
    sid, closed, sibling, own = "sess-own-1", "g-115-6090-a", "g-115-6090-b", "g-115-6090-c"
    torn = b'{"entry_type":"note","content":"cut \xe2\x80\n'
    stale = json.dumps({"entry_type": "phase_start", "phase": "phase-4-execute",
                        "timestamp": "2026-07-19T14:00:00", "goal_id": closed}).encode("utf-8")
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        for label, own_row, expect in (("no-own-row", False, ""), ("own-row", True, own)):
            sub = Path(td) / label
            sub.mkdir()
            repo = _setup_mind_repo(sub)
            prod = _setup_product_repo(sub)
            bdir = repo / "agents" / "zeta" / "sessions" / sid
            bdir.mkdir(parents=True)
            (bdir / "binding.yaml").write_text("agent: zeta\nmode: autonomous\n")
            diary = repo / "agents" / "zeta" / "session" / "execution-diary.jsonl"
            assert repo.resolve() in diary.resolve().parents, f"fixture path escaped the temp repo: {diary}"
            diary.write_bytes(torn + stale + b"\n")
            with pytest.raises(UnicodeDecodeError):  # positive control: the fixture really is torn
                diary.read_bytes().decode("utf-8")
            _seed_in_flight(repo, "zeta", "sess-sibling", sibling)
            if own_row:
                _seed_in_flight(repo, "zeta", sid, own)
            # No MIND_AGENT: the production shape, agent from the binding, goal from the sid's row.
            r = _run_hook(repo, _payload(f"git -C {_to_bash_path(prod)} push origin main", prod, sid=sid))
            assert r.returncode == 0, f"{label}: crashed: {r.stderr!r}"
            entries = yaml.safe_load(_pd_store(repo).read_text())
            assert len(entries) == 1, f"{label}: {entries}"
            assert entries[0]["goal_id"] == expect, (
                f"{label}: expected goal_id {expect!r} (diary named closed {closed!r}, "
                f"sibling Body holds {sibling!r}): {entries[0]}")


def test_hook_registers_untagged_when_no_world_resolves():
    """: with no WORLD_PATH there is no team-state to read a claim row from. The push must
    still register an obligation, and its goal_id must be EMPTY — not the stale goal the diary names
    (the fixture's conf is the default one, with an empty WORLD_PATH)."""
    import yaml
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_mind_repo(Path(td))
        prod = _setup_product_repo(Path(td))
        sid = "sess-noworld-1"
        bdir = repo / "agents" / "zeta" / "sessions" / sid
        bdir.mkdir(parents=True)
        (bdir / "binding.yaml").write_text("agent: zeta\nmode: autonomous\n")
        _seed_diary(repo, "zeta", "g-115-6090-a")
        r = _run_hook(repo, _payload(f"git -C {_to_bash_path(prod)} push origin main", prod, sid=sid))
        assert r.returncode == 0, f"crashed: {r.stderr!r}"
        entries = yaml.safe_load(_pd_store(repo).read_text())
        assert len(entries) == 1 and entries[0]["goal_id"] == "", f"expected one untagged obligation: {entries}"


def test_hook_ignores_git_stash_push():
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_mind_repo(Path(td))
        prod = _setup_product_repo(Path(td))
        r = _run_hook(repo, _payload(f"git -C {_to_bash_path(prod)} stash push", prod),
                      MIND_AGENT="zeta")
        assert r.returncode == 0
        assert not _pd_store(repo).exists(), "git stash push wrongly registered a deploy obligation"


def test_hook_ignores_dry_run():
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_mind_repo(Path(td))
        prod = _setup_product_repo(Path(td))
        pd = _to_bash_path(prod)
        # Every dry-run form must register NOTHING — including short `-n` as a
        # TRAILING token (no following space): the -a fresh-eyes
        # finding was that `*" -n "*` alone missed `git push -n` /
        # `git push origin main -n`, registering a false-positive obligation.
        for cmd in (f"git -C {pd} push --dry-run",
                    f"git -C {pd} push -n",
                    f"git -C {pd} push origin main -n"):
            r = _run_hook(repo, _payload(cmd, prod), MIND_AGENT="zeta")
            assert r.returncode == 0
            assert not _pd_store(repo).exists(), f"dry-run form wrongly registered: {cmd}"


def test_hook_ignores_non_push_and_echo_push():
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_mind_repo(Path(td))
        prod = _setup_product_repo(Path(td))
        for cmd in ("ls -la", 'echo "remember to push"', f"git -C {_to_bash_path(prod)} log"):
            r = _run_hook(repo, _payload(cmd, prod), MIND_AGENT="zeta")
            assert r.returncode == 0
        assert not _pd_store(repo).exists(), "a non-push command wrongly registered"


def test_hook_skips_repo_without_origin_remote():
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_mind_repo(Path(td))
        # product repo with NO origin remote
        prod = Path(td) / "noremote"
        prod.mkdir()
        env = _hermetic_env()
        for cmd in (["git", "init", "-q"], ["git", "config", "user.email", "t@t"],
                    ["git", "config", "user.name", "t"]):
            subprocess.run(cmd, cwd=prod, env=env, capture_output=True, timeout=30)
        (prod / "f").write_text("x")
        subprocess.run(["git", "add", "."], cwd=prod, env=env, capture_output=True, timeout=30)
        subprocess.run(["git", "commit", "-q", "-m", "i"], cwd=prod, env=env, capture_output=True, timeout=30)
        r = _run_hook(repo, _payload(f"git -C {_to_bash_path(prod)} push", prod), MIND_AGENT="zeta")
        assert r.returncode == 0
        assert not _pd_store(repo).exists(), "push in a repo with no origin remote wrongly registered"


def test_hook_resolves_agent_from_session_binding():
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_mind_repo(Path(td))
        prod = _setup_product_repo(Path(td))
        sid = "sess-xyz-9"
        bdir = repo / "agents" / "zeta" / "sessions" / sid
        bdir.mkdir(parents=True)
        (bdir / "binding.yaml").write_text("agent: zeta\nmode: autonomous\n")
        _seed_in_flight(repo, "zeta", sid, "g-115-2688-a")
        # No MIND_AGENT -> must resolve from binding.
        r = _run_hook(repo, _payload(f"git -C {_to_bash_path(prod)} push", prod, sid=sid))
        assert r.returncode == 0, f"crashed: {r.stderr!r}"
        assert _pd_store(repo).exists(), "binding-resolved obligation missing"
        import yaml
        assert yaml.safe_load(_pd_store(repo).read_text())[0]["goal_id"] == "g-115-2688-a", \
            "goal_id not resolved from the binding-resolved session's claim row"


def test_hook_fail_open_empty_stdin():
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_mind_repo(Path(td))
        assert _run_hook(repo, "").returncode == 0
        assert _run_hook(repo, '{"tool_input":{"command":"ls"}}').returncode == 0


# ── Defect 1: resolve landed-detection () ─────────────────────────
# cmd_resolve tests run IN-PROCESS (import the module, fake subprocess.run) so
# BOTH the deploy-verify hop AND the gh landed-detection probes are driven
# deterministically without a network, a real repo, or a fake-gh-on-PATH. The
# gate test (test_pending_deploys_gate.py) covers the end-to-end subprocess
# wiring + store-clearing through the SG-b gate.

import contextlib  # noqa: E402
import io  # noqa: E402
import importlib.util  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from unittest.mock import patch  # noqa: E402


def _load_pd():
    spec = importlib.util.spec_from_file_location("pending_deploys_mod", TRACKER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_PD = _load_pd()


class _FakeProc:
    def __init__(self, returncode, stdout):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = ""


def _fake_run(deploy_rc, deploy_status, *, default_branch="main",
              ahead_by="5", merged="0", sha_present=True, gh_calls=None,
              flaky_pc=False):
    """subprocess.run stand-in: routes deploy-verify.sh -> (rc, status JSON) and
    `gh api ...` -> the landed-detection + rebase-orphan probe values (default
    branch / ahead_by / merged-PR count / commit-exists). default_branch=None
    simulates an unusable gh; sha_present=False simulates a REBASE ORPHAN the
    remote never saw (bare repos/<repo>/commits/<sha> -> 404/422). flaky_pc
    simulates a TRANSIENT gh error (rate-limit/timeout) on ONLY the re-confirm
    default-branch read: the 1st bare repos/<repo> read succeeds, the 2nd
    fails (Finding 1 fail-safe boundary)."""
    pc = {"n": 0}   # counts bare repos/<repo> default-branch reads: the positive
                    # control + the post-Finding-1 re-confirm. Drives flaky_pc.
    def run(cmd, **kw):
        joined = " ".join(str(c) for c in cmd)
        if "deploy-verify.sh" in joined:
            return _FakeProc(deploy_rc, json.dumps({"status": deploy_status}))
        if cmd and str(cmd[0]) == "gh":
            if gh_calls is not None:
                gh_calls.append(joined)
            api = str(cmd[2]) if len(cmd) > 2 else ""
            if "/compare/" in api:
                return _FakeProc(0, ahead_by)
            if "/pulls" in api:                  # repos/<repo>/commits/<sha>/pulls
                return _FakeProc(0, merged)
            if "/commits/" in api:               # bare commit lookup (rebase-orphan probe)
                return _FakeProc(0, "f" * 40) if sha_present else _FakeProc(1, "")
            # bare repos/<repo> -q .default_branch: the positive control AND (post
            # Finding 1) the re-confirm read. flaky_pc fails ONLY the 2nd read.
            pc["n"] += 1
            if default_branch is None or (flaky_pc and pc["n"] >= 2):
                return _FakeProc(1, "")          # gh error -> positive control fails
            return _FakeProc(0, default_branch)  # repos/<repo> -q .default_branch
        return _FakeProc(0, "")
    return run


def _resolve_in_process(store, repo, sha, runner):
    args = SimpleNamespace(repo=repo, sha=sha, dir="", timeout_mins=None,
                           subprocess_timeout=None, store=str(store), agent=None)
    buf = io.StringIO()
    with patch.object(_PD.subprocess, "run", runner), contextlib.redirect_stdout(buf):
        rc = _PD.cmd_resolve(args)
    line = [l for l in buf.getvalue().splitlines() if l.strip().startswith("{")][-1]
    return rc, json.loads(line)


def _seed_store(store, repo, sha):
    _tracker(store, "add", "--repo", repo, "--sha", sha, "--goal-id", "g-1")


def _store_shas(store):
    return {e["sha"] for e in json.loads(_tracker(store, "list", "--json").stdout)}


def test_resolve_clears_on_ancestor_landed():
    """deploy-verify FAILED, but the sha is an ancestor of the default branch
    (ahead_by==0) -> landed-detection clears the entry (rc 0, landed_via)."""
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        sha = "a" * 40
        _seed_store(store, "o/r", sha)
        rc, out = _resolve_in_process(store, "o/r", sha,
                                      _fake_run(1, "failed", ahead_by="0"))
        assert rc == 0, out
        assert out["cleared"] is True and out["landed_via"].startswith("ancestor:"), out
        assert sha not in _store_shas(store), "ancestor-landed entry not cleared"


def test_resolve_clears_on_merged_pr():
    """deploy-verify UNVERIFIED, sha NOT an ancestor, but its PR is merged ->
    landed-detection clears the entry (rc 0, landed_via=merged-pr)."""
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        sha = "b" * 40
        _seed_store(store, "o/r", sha)
        rc, out = _resolve_in_process(store, "o/r", sha,
                                      _fake_run(2, "unverified", ahead_by="7", merged="1"))
        assert rc == 0, out
        assert out["cleared"] is True and out["landed_via"] == "merged-pr", out
        assert sha not in _store_shas(store), "merged-pr entry not cleared"


def test_resolve_keeps_when_not_landed():
    """deploy-verify FAILED and the sha neither is an ancestor nor has a merged
    PR -> entry KEPT, rc mirrors deploy-verify (1)."""
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        sha = "c" * 40
        _seed_store(store, "o/r", sha)
        rc, out = _resolve_in_process(store, "o/r", sha,
                                      _fake_run(1, "failed", ahead_by="4", merged="0"))
        assert rc == 1, out
        assert out["cleared"] is False, out
        assert sha in _store_shas(store), "genuinely-failed entry must be kept"


def test_resolve_keeps_when_gh_unusable():
    """FAIL-SAFE: deploy-verify FAILED and gh cannot read the default branch
    (positive control fails) -> entry KEPT, never a spurious clear (rb-3434)."""
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        sha = "d" * 40
        _seed_store(store, "o/r", sha)
        rc, out = _resolve_in_process(store, "o/r", sha,
                                      _fake_run(1, "failed", default_branch=None))
        assert rc == 1, out
        assert out["cleared"] is False, out
        assert sha in _store_shas(store), "gh-unusable must NOT clear (fail-safe)"


def test_resolve_ok_path_skips_landed_check():
    """Regression: an ok CI verdict clears WITHOUT invoking landed-detection
    (no gh call) -- landed-detection is only for the failed/unverified path."""
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        sha = "e" * 40
        _seed_store(store, "o/r", sha)
        gh_calls = []
        rc, out = _resolve_in_process(store, "o/r", sha,
                                      _fake_run(0, "ok", gh_calls=gh_calls))
        assert rc == 0 and out["cleared"] is True, out
        assert "landed_via" not in out, "ok path must not report landed_via"
        assert gh_calls == [], "landed-detection must not run on the ok path"
        assert sha not in _store_shas(store)


# ──  / rb-4737: rebase-orphan retirement + non-deploying-branch skip ──

def test_resolve_retires_rebased_away():
    """deploy-verify UNVERIFIED, sha did NOT land (not ancestor, no merged PR),
    AND the sha is ABSENT from origin (rebase orphan: superseded by git pull
    --rebase, never pushed) -> retire the phantom entry (rc 0, retired_via)."""
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        sha = "a" * 40
        _seed_store(store, "o/r", sha)
        rc, out = _resolve_in_process(store, "o/r", sha,
                                      _fake_run(2, "unverified", ahead_by="7",
                                                merged="0", sha_present=False))
        assert rc == 0, out
        assert out["cleared"] is True and out.get("retired_via") == "rebased-away", out
        assert sha not in _store_shas(store), "rebased-away phantom not retired"


def test_resolve_keeps_present_sha_not_retired():
    """Boundary: a sha that IS on origin (present) but deploy FAILED and did not
    land must be KEPT — never mis-retired as rebased-away (the absent-check must
    not over-retire a genuinely-failing deploy)."""
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        sha = "c" * 40
        _seed_store(store, "o/r", sha)
        rc, out = _resolve_in_process(store, "o/r", sha,
                                      _fake_run(1, "failed", ahead_by="4",
                                                merged="0", sha_present=True))
        assert rc == 1, out
        assert out["cleared"] is False and "retired_via" not in out, out
        assert sha in _store_shas(store), "present-but-failed sha must be kept"


def test_resolve_rebased_away_gated_by_positive_control():
    """FAIL-SAFE: if gh cannot read the default branch (positive control fails),
    the absent-check must NOT retire even a would-be rebase-orphan — an unusable
    gh is not evidence of absence (rb-4740). Entry kept, rc mirrors deploy."""
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        sha = "d" * 40
        _seed_store(store, "o/r", sha)
        rc, out = _resolve_in_process(store, "o/r", sha,
                                      _fake_run(2, "unverified", default_branch=None,
                                                sha_present=False))
        assert rc == 2, out
        assert out["cleared"] is False, out
        assert sha in _store_shas(store), "gh-unusable must never retire (fail-safe)"


def test_resolve_keeps_on_flaky_positive_control_reconfirm():
    """Finding 1 (fresh-eyes ): the commit-lookup and the positive
    control are SEPARATE gh calls; _gh collapses every non-zero exit to None, so
    a TRANSIENT error (rate-limit 403 / timeout) on ONLY the commit-lookup would
    — without the re-confirm — be misread as genuine absence and RETIRE a real
    obligation. Here the 1st default-branch read (positive control) succeeds, the
    commit-lookup returns not-found, and the RE-CONFIRM default-branch read fails
    (transient). The entry MUST be kept (fail-safe), never retired."""
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        sha = "e" * 40
        _seed_store(store, "o/r", sha)
        rc, out = _resolve_in_process(store, "o/r", sha,
                                      _fake_run(2, "unverified", ahead_by="7",
                                                merged="0", sha_present=False,
                                                flaky_pc=True))
        assert rc == 2, out
        assert out["cleared"] is False and "retired_via" not in out, out
        assert sha in _store_shas(store), \
            "transient gh error on re-confirm must never retire (Finding 1 fail-safe)"


# ── : the landed waiver and a FAILED merge commit ─────────────────
# A merge-registered entry () records GitHub's merge commit. That sha is
# landed BY CONSTRUCTION: it is an ancestor of its base branch, and it belongs to
# the merged PR it closes in every case, so `_landed_on_default` answers "landed"
# for it on any verdict. The waiver exists for PR-BRANCH shas (rb-4616 sub-classes
# A and B), which a merge commit is not. A completed FAILURE on the merge commit
# is the red deploy the gate exists to hold, so only that verdict is withheld.

def _add_entry(store, repo, sha, *, merge=False, goal="g-1"):
    """Write an entry the way its production writer does: `add` for a push,
    `register-merge` (via + pr) for a merge."""
    extra = {"via": "pr-merge", "pr": 7} if merge else {}
    assert _PD._append_entry(Path(store), repo, sha, goal, "", **extra)


def _ledger_rows(store):
    led = Path(store).with_name("pending-deploy-resolutions.jsonl")
    if not led.is_file():
        return []
    return [json.loads(l) for l in led.read_text(encoding="utf-8").splitlines() if l.strip()]


def test_resolve_keeps_a_failed_merge_commit_although_it_is_landed():
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        sha = "a" * 40
        _add_entry(store, "o/r", sha, merge=True)
        # both landed probes answer "landed": the old waiver would clear this entry
        rc, out = _resolve_in_process(store, "o/r", sha,
                                      _fake_run(1, "failed", ahead_by="0", merged="1"))
        assert rc == 1, out
        assert out["cleared"] is False, out
        assert out["waiver_withheld"] == "merge-commit-failed", out
        assert sha in _store_shas(store), "a failed merge commit must stay pending"


def test_resolve_still_clears_a_failed_superseded_pr_branch_entry():
    """rb-4616 sub-class A: a PR-branch sha whose CI failed, then the PR merged under
    another commit. The entry is push-registered, so the waiver still applies."""
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        sha = "b" * 40
        _add_entry(store, "o/r", sha)
        rc, out = _resolve_in_process(store, "o/r", sha,
                                      _fake_run(1, "failed", ahead_by="7", merged="1"))
        assert rc == 0, out
        assert out["cleared"] is True and out["landed_via"] == "merged-pr", out
        assert "waiver_withheld" not in out, out
        assert sha not in _store_shas(store), "a superseded PR-branch entry must clear"


def test_resolve_still_retires_a_rebased_away_entry_of_either_kind():
    """The rule withholds the landed waiver only: a sha the remote never saw has
    nothing to verify, whichever way it was registered. A push entry reaches the
    absent-check through a not-landed answer; a merge commit is landed by
    construction, so its probes answer landed and only the withheld waiver lets it
    through to the same check."""
    for merge, probes in ((False, {"ahead_by": "7", "merged": "0"}),
                          (True, {"ahead_by": "0", "merged": "1"})):
        with tempfile.TemporaryDirectory() as td:
            store = Path(td) / "pd.yaml"
            sha = "c" * 40
            _add_entry(store, "o/r", sha, merge=merge)
            rc, out = _resolve_in_process(store, "o/r", sha,
                                          _fake_run(1, "failed", sha_present=False, **probes))
            assert rc == 0, (merge, out)
            assert out.get("retired_via") == "rebased-away", (merge, out)
            assert sha not in _store_shas(store), merge


def test_resolve_still_waives_an_unverified_merge_commit():
    """The boundary of this change: only a FAILED verdict is withheld. An unverified
    one (run pending, no run for the sha, API error) clears as before; whether it
    should is measured by `outcomes` before it is decided."""
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        sha = "d" * 40
        _add_entry(store, "o/r", sha, merge=True)
        rc, out = _resolve_in_process(store, "o/r", sha,
                                      _fake_run(2, "unverified", ahead_by="0", merged="1"))
        assert rc == 0, out
        assert out["cleared"] is True and out["landed_via"].startswith("ancestor:"), out


def test_resolve_ledger_has_one_row_per_verdict_with_the_registration_kind():
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        a, b, c = "a" * 40, "b" * 40, "c" * 40
        _add_entry(store, "o/r", a)                       # push, failed, landed
        _add_entry(store, "o/r", b, merge=True)           # merge, failed, landed by construction
        _add_entry(store, "o/r", c, goal="g-2")           # push, ok
        _resolve_in_process(store, "o/r", a, _fake_run(1, "failed", ahead_by="0"))
        _resolve_in_process(store, "o/r", b, _fake_run(1, "failed", ahead_by="0", merged="1"))
        _resolve_in_process(store, "o/r", c, _fake_run(0, "ok"))
        rows = _ledger_rows(store)
        assert [(r["sha"], r["registered_via"], r["status"], r["rc"], r["outcome"]) for r in rows] == [
            (a, "push", "failed", 0, "waived-landed"),
            (b, "pr-merge", "failed", 1, "kept"),
            (c, "push", "ok", 0, "verified"),
        ], rows
        assert rows[0]["landed_via"].startswith("ancestor:") and rows[0]["goal_id"] == "g-1", rows[0]
        assert rows[1]["waiver_withheld"] == "merge-commit-failed", rows[1]
        assert rows[2]["goal_id"] == "g-2" and all(r["repo"] == "o/r" and r["ts"] for r in rows), rows


def test_resolve_verdict_survives_an_unwritable_ledger():
    """The ledger write runs between the decision and the print, and main() turns any
    exception into rc 0, which the gate reads as `verified`. It must never raise."""
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        (Path(td) / "pending-deploy-resolutions.jsonl").mkdir()   # appending to a directory fails
        a, b = "a" * 40, "b" * 40
        _add_entry(store, "o/r", a)
        _add_entry(store, "o/r", b, merge=True)
        rc, out = _resolve_in_process(store, "o/r", a, _fake_run(1, "failed", ahead_by="0"))
        assert (rc, out["cleared"]) == (0, True), out
        rc, out = _resolve_in_process(store, "o/r", b, _fake_run(1, "failed", ahead_by="0", merged="1"))
        assert (rc, out["cleared"]) == (1, False), out
        assert _store_shas(store) == {b}


def _outcomes(store, *extra):
    r = _tracker(store, "outcomes", *extra)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_outcomes_counts_failed_waivers_per_kind_and_a_zero_is_reachable():
    """The query for  outcome 1: resolves cleared with a landed_via while
    deploy-verify's status was failed, per registration kind. The control is in the
    same run: the push kind counts 2 from real resolves, and the merge kind's zero
    is shown reachable by a row shaped as the pre-change resolve wrote it."""
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        shas = ["1" * 40, "2" * 40, "3" * 40, "4" * 40]
        _add_entry(store, "o/r", shas[0])
        _add_entry(store, "o/r", shas[1])
        _add_entry(store, "o/r", shas[2], merge=True)
        _add_entry(store, "o/r", shas[3])
        _resolve_in_process(store, "o/r", shas[0], _fake_run(1, "failed", ahead_by="0"))
        _resolve_in_process(store, "o/r", shas[1], _fake_run(1, "failed", ahead_by="9", merged="1"))
        _resolve_in_process(store, "o/r", shas[2], _fake_run(1, "failed", ahead_by="0", merged="1"))
        _resolve_in_process(store, "o/r", shas[3], _fake_run(0, "ok"))
        out = _outcomes(store)
        assert out["verdict"] == "measured" and out["ledger_rows"] == 4, out
        push, merge = out["by_registered_via"]["push"], out["by_registered_via"]["pr-merge"]
        assert (push["entries"], push["verified"], push["failed_cleared_landed"]) == (3, 1, 2), push
        assert (merge["entries"], merge["failed_cleared_landed"], merge["failed_kept_withheld"]) == (1, 0, 1), merge
        # reachability of the merge kind's zero: the pre-change shape of the same row
        led = Path(td) / "pending-deploy-resolutions.jsonl"
        with open(led, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": "2026-11-21T00:00:00", "repo": "o/r", "sha": "5" * 40,
                                 "goal_id": "g-9", "registered_via": "pr-merge", "status": "failed",
                                 "rc": 0, "outcome": "waived-landed", "landed_via": "ancestor:main"}) + "\n")
        assert _outcomes(store)["by_registered_via"]["pr-merge"]["failed_cleared_landed"] == 1


def test_outcomes_says_no_data_when_nothing_was_ever_resolved():
    """An empty ledger is not a measured zero: a writer that never fired and a guard
    that never needed to waive read the same, and only the denominator separates them."""
    with tempfile.TemporaryDirectory() as td:
        out = _outcomes(Path(td) / "pd.yaml")
        assert out["verdict"] == "no-data" and out["ledger_rows"] == 0 and out["ledger_exists"] is False, out


def test_outcomes_window_and_unparsed_lines_are_stated():
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        led = Path(td) / "pending-deploy-resolutions.jsonl"
        row = {"repo": "o/r", "sha": "6" * 40, "goal_id": "g-1", "registered_via": "push",
               "status": "failed", "rc": 0, "outcome": "waived-landed", "landed_via": "merged-pr"}
        led.write_text("\n".join([json.dumps(dict(row, ts="2026-01-01T00:00:00")),
                                  "{torn line",
                                  json.dumps(dict(row, ts="2026-11-21T00:00:00", sha="7" * 40))]) + "\n",
                       encoding="utf-8")
        whole = _outcomes(store)
        assert whole["ledger_rows"] == 2 and whole["unparsed_lines"] == 1, whole
        assert whole["by_registered_via"]["push"]["failed_cleared_landed"] == 2, whole
        win = _outcomes(store, "--since", "2026-06-01T00:00:00")
        assert win["rows_in_window"] == 1 and win["since"] == "2026-06-01T00:00:00", win
        assert win["by_registered_via"]["push"]["failed_cleared_landed"] == 1, win
        led.write_text("{torn\n{torn\n", encoding="utf-8")
        assert _outcomes(store)["verdict"] == "unreadable", "all-unparsed must not read as no-data"


def test_outcomes_counts_entries_by_their_latest_row_not_probes():
    """A kept entry is re-probed at every close, so rows are probes, not outcomes: one
    failed merge commit kept three times is ONE entry, and a push entry kept twice and
    then waived is one waiver, not two keeps plus a waiver."""
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        led = Path(td) / "pending-deploy-resolutions.jsonl"
        base = {"repo": "o/r", "goal_id": "g-1", "rc": 1, "landed_via": ""}
        rows = [dict(base, sha="a" * 40, registered_via="pr-merge", status="failed", outcome="kept",
                     waiver_withheld="merge-commit-failed", ts="2026-11-20T01:00:00"),
                dict(base, sha="a" * 40, registered_via="pr-merge", status="failed", outcome="kept",
                     waiver_withheld="merge-commit-failed", ts="2026-11-20T02:00:00"),
                dict(base, sha="a" * 40, registered_via="pr-merge", status="failed", outcome="kept",
                     waiver_withheld="merge-commit-failed", ts="2026-11-20T03:00:00"),
                dict(base, sha="b" * 40, registered_via="push", status="failed", outcome="kept",
                     ts="2026-11-20T01:00:00"),
                dict(base, sha="b" * 40, registered_via="push", status="failed", outcome="kept",
                     ts="2026-11-20T02:00:00"),
                dict(base, sha="b" * 40, registered_via="push", status="failed", rc=0,
                     outcome="waived-landed", landed_via="merged-pr", ts="2026-11-20T03:00:00")]
        led.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        out = _outcomes(store)
        merge, push = out["by_registered_via"]["pr-merge"], out["by_registered_via"]["push"]
        assert (merge["entries"], merge["probes"], merge["failed_kept_withheld"]) == (1, 3, 1), merge
        assert (push["entries"], push["probes"], push["failed_cleared_landed"],
                push["failed_kept_not_landed"]) == (1, 3, 1, 0), push


def _setup_branch_repo(td) -> Path:
    """A real git repo whose current branch is `main` and whose origin/HEAD is
    set locally (no network) to origin/main, so _push_branch_deploys can resolve
    current-vs-default without a remote."""
    repo = Path(td) / "branchrepo"
    repo.mkdir()
    env = _hermetic_env(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")

    def g(*a):
        subprocess.run(["git", "-C", str(repo), *a], env=env,
                       capture_output=True, text=True, timeout=30)

    g("init", "-q")
    g("config", "user.email", "t@t")
    g("config", "user.name", "t")
    (repo / "f.txt").write_text("x\n")
    g("add", ".")
    g("commit", "-q", "-m", "init")
    g("branch", "-M", "main")  # name the branch `main` regardless of git's default
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                          env=env, capture_output=True, text=True, timeout=30).stdout.strip()
    # Simulate origin/main + origin/HEAD LOCALLY (no network fetch needed).
    g("update-ref", "refs/remotes/origin/main", head)
    g("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    return repo


def test_add_registers_on_default_branch():
    """A commit on the repo's default branch (main) DOES register — the deploy
    workflow triggers there, so the obligation is real."""
    with tempfile.TemporaryDirectory() as td:
        repo = _setup_branch_repo(td)
        store = Path(td) / "pd.yaml"
        _tracker(store, "add", "--repo", "o/r", "--sha", "a" * 40,
                 "--goal-id", "g-1", "--dir", str(repo))
        assert _tracker(store, "has-pending").returncode == 0, \
            "default-branch push must register a deploy obligation"


def test_add_skips_non_default_branch():
    """A commit on a docs/side branch (not the default) does NOT trigger the
    deploy workflow, so it must be SKIPPED at registration (g-115-2925 / rb-4737,
    the 50fc8d1 docs/operator-hardening phantom class)."""
    with tempfile.TemporaryDirectory() as td:
        repo = _setup_branch_repo(td)
        subprocess.run(["git", "-C", str(repo), "checkout", "-q", "-b", "docs/x"],
                       env=_hermetic_env(), capture_output=True, text=True, timeout=30)
        store = Path(td) / "pd.yaml"
        _tracker(store, "add", "--repo", "o/r", "--sha", "b" * 40,
                 "--goal-id", "g-2", "--dir", str(repo))
        assert _tracker(store, "has-pending").returncode == 1, \
            "non-default-branch push must be skipped (no deploy obligation)"


def test_add_fail_open_non_git_dir():
    """FAIL-OPEN: a --dir that is not a git repo (branch unresolvable) must still
    register — the branch skip only fires on a CONFIRMED non-default branch."""
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        _tracker(store, "add", "--repo", "o/r", "--sha", "a" * 40,
                 "--goal-id", "g-1", "--dir", str(Path(td) / "not-a-repo"))
        assert _tracker(store, "has-pending").returncode == 0, \
            "non-git --dir must fail-open (register), never silently skip"


# ── : an owner-less repo is unresolvable BY CONSTRUCTION ──────────
#
# guard-4166: this fix's effect is an ABSENCE — a malformed row stops being
# recorded — and an absence assertion is satisfied by the DO-NOTHING world. A
# cmd_add that recorded nothing at all would also pass "the bad row is not in
# the store". So the refusal assertions below are deliberately PAIRED with a
# positive-existence control in the SAME test: the qualified row must STILL be
# recorded. Under a mutant that reverts the guard, the refusal assertions go
# RED while the control stays GREEN — that asymmetry is the evidence, not the
# redness. Do NOT "simplify" the control away; without it both halves would be
# green against a completely dead cmd_add.

def test_tracker_add_still_records_qualified_repo():
    """POSITIVE CONTROL for the two refusal pins below (guard-4166).

    It lives in its OWN test on purpose. Folded into the refusal test it would
    be unobservable: the refusal assertion fires first, so the test would go
    red under the mutant before this half ever executed, and 'is the control
    still green?' — the actual evidence — could not be answered. Separate, the
    mutation run reads directly: this GREEN, the two refusal pins RED.
    """
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        ok = _tracker(store, "add", "--repo", "example-owner/Ayoai-Operator", "--sha", "b" * 40,
                      "--goal-id", "g-1", "--dir", "/d")
        assert ok.returncode == 0, f"qualified repo must still record: {ok.stderr}"
        rows = json.loads(_tracker(store, "list", "--json").stdout)
        assert [r["repo"] for r in rows] == ["example-owner/Ayoai-Operator"], rows


def test_tracker_add_refuses_owner_less_repo():
    """`gh api repos/Ayoai-Operator` is a 404 on every box and in every session,
    so recording that row manufactures an obligation that can never clear —
    measured: two such rows sat unresolvable for 19 days (g-335-1313)."""
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        bad = _tracker(store, "add", "--repo", "Ayoai-Operator", "--sha", "1aa65b9",
                       "--goal-id", "g-335-809", "--dir", "")
        assert bad.returncode == 2, f"expected refusal rc=2, got {bad.returncode}"
        assert "REFUSED" in bad.stderr, bad.stderr
        rows = json.loads(_tracker(store, "list", "--json").stdout)
        assert rows == [], f"malformed row must not be stored: {rows}"


def test_tracker_resolve_reports_malformed_repo_as_usage_error():
    """rc 3 ('usage error (kept)') separates an unresolvable entry from a
    transient gh failure. Both previously printed rc=2 through the gate's
    catch-all else-branch, so the log line could not tell a reader whether to
    inspect the ENTRY or re-check gh auth — and two agents chose gh, twice."""
    with tempfile.TemporaryDirectory() as td:
        store = Path(td) / "pd.yaml"
        r = _tracker(store, "resolve", "--repo", "Ayoai-Operator", "--sha", "1aa65b9")
        assert r.returncode == 3, f"expected rc=3, got {r.returncode}: {r.stdout}{r.stderr}"
        out = json.loads(r.stdout)
        assert out["status"] == "malformed-repo", out
        assert out["cleared"] is False, out


# ── : a PR-merge landing registers the merge commit, a branch push does not ──
#
# A protected default branch forces branch -> PR -> `gh pr merge`. The push path
# registers nothing for the PR branch (, test_add_skips_non_default_branch)
# and `gh pr merge` carries no `git push`, so the gate was silent on the mandatory
# flow. The fix nominates a PR from the command text and registers only what GitHub
# confirms: PR MERGED into the default branch, entry sha = its merge commit.
#
# guard-4166: most assertions here are ABSENCES (an open PR, an --auto merge, a
# variable repo register nothing), and a do-nothing hook satisfies every one of
# them. So each absence is paired with a positive control through the SAME hook
# and store (test_hook_registers_on_gh_pr_merge_of_a_merged_pr), the absence tests
# assert gh WAS (or was not) consulted via calls.log, and the matched pair is run
# against mutants (see the  closure note).

_MERGE_SHA = "c" * 40
_TRIAL_SHA = "d" * 40


def _pull_json(*, merged, sha, base_ref="main", default_branch="main"):
    """The fields of GET repos/<o>/<n>/pulls/<k> this code reads. An OPEN PR carries the
    sha of GitHub's TRIAL merge in merge_commit_sha, which is why `merged` is checked."""
    return json.dumps({"state": "closed" if merged else "open", "merged": merged,
                       "merge_commit_sha": sha,
                       "base": {"ref": base_ref, "repo": {"default_branch": default_branch}}})


def _fake_gh(td: Path, pulls: dict) -> Path:
    """A `gh` behind the GH_BIN seam. `gh api repos/<o>/<n>/pulls/<k>` prints pulls["<o>/<n>#<k>"]
    if present, else 404s on stderr with rc 1 as real gh does. Every call lands in calls.log,
    so a test can prove gh was or was not consulted."""
    d = td / "fakegh"
    d.mkdir()
    for key, body in pulls.items():
        repo, num = key.split("#")
        (d / (repo.replace("/", "_") + "_pulls_" + num + ".json")).write_text(body)
    gh = d / "gh"
    gh.write_text('#!/usr/bin/env bash\n'
                  'echo "$*" >> "$FAKE_GH_DIR/calls.log"\n'
                  'if [ "$1" = api ]; then\n'
                  '  p="${2#repos/}"; f="$FAKE_GH_DIR/$(printf %s "$p" | tr / _).json"\n'
                  '  if [ -f "$f" ]; then cat "$f"; exit 0; fi\n'
                  'fi\n'
                  'echo "{\\"message\\":\\"Not Found\\"}" >&2; exit 1\n')
    gh.chmod(0o755)
    return d


def _gh_env(d: Path) -> dict:
    return {"GH_BIN": str(d / "gh"), "FAKE_GH_DIR": str(d)}


def _gh_calls(d: Path) -> list:
    log = d / "calls.log"
    return log.read_text().splitlines() if log.exists() else []


def _entries(repo: Path) -> list:
    import yaml
    store = _pd_store(repo)
    return (yaml.safe_load(store.read_text()) or []) if store.exists() else []


def _merged_218() -> dict:
    return {"owner/prod#218": _pull_json(merged=True, sha=_MERGE_SHA)}


# -- the parser: shapes measured over the fleet's own `gh pr merge` calls --

_DEFAULT = "owner/prod"
_SHA = "7" * 40


def test_parse_merge_commands_reads_the_measured_shapes():
    cases = [
        # (command, default repo, expected [(repo, pr, skip)])
        ("gh pr merge 382 --squash --delete-branch 2>&1", _DEFAULT, [(_DEFAULT, 382, None)]),
        ("gh pr merge 5 --squash --match-head-commit " + _SHA, _DEFAULT, [(_DEFAULT, 5, None)]),
        ("gh pr merge 810 -R o/p --squash --match-head-commit " + _SHA
         + ' --subject "feat(x): a; b | c"', _DEFAULT, [("o/p", 810, None)]),
        ("gh pr merge 1008 --repo o/p --squash > $S/m.out 2> $S/m.err", _DEFAULT, [("o/p", 1008, None)]),
        ("gh pr merge 5 --repo=o/p --merge", "", [("o/p", 5, None)]),
        ("gh pr merge 5 -Ro/p --merge", "", [("o/p", 5, None)]),
        ("gh pr merge https://github.com/o/p/pull/77 --merge", "", [("o/p", 77, None)]),
        ("cd /x && gh pr merge 87 --merge && gh pr merge 88 --merge", _DEFAULT,
         [(_DEFAULT, 87, None), (_DEFAULT, 88, None)]),
        ("timeout 60 gh pr merge 5 --merge", _DEFAULT, [(_DEFAULT, 5, None)]),
        ("x=$(gh pr merge 5 --merge)", _DEFAULT, [(_DEFAULT, 5, None)]),
        ("gh pr merge 9 \\\n  --squash", _DEFAULT, [(_DEFAULT, 9, None)]),
        # nominated only when nothing about it has to be GUESSED
        ("gh pr merge 1012 --repo $R --squash", _DEFAULT, [(None, None, "repo-flag-not-literal")]),
        ("gh pr merge $n --squash", _DEFAULT, [(None, None, "pr-id-not-literal")]),
        ("gh pr merge my-branch --squash", _DEFAULT, [(None, None, "pr-id-not-literal")]),
        ("gh pr merge --squash --match-head-commit " + _SHA, _DEFAULT, [(None, None, "no-pr-id")]),
        ("gh pr merge 5 --merge", "", [(None, None, "no-repo")]),
        ("gh pr merge 34 --squash --auto --delete-branch", _DEFAULT, [(None, None, "auto-merge")]),
        # a `;` inside a quoted value must not end the segment before the flag that follows it
        ('gh pr merge 810 --subject "a; b" --auto', _DEFAULT, [(None, None, "auto-merge")]),
        ("gh pr merge --help", _DEFAULT, [(None, None, "help")]),
        # not a `gh pr merge` command word at all
        ('echo "gh pr merge 5"', _DEFAULT, []),
        ("gh pr mergeable 5", _DEFAULT, []),
        ("gh pr view 5", _DEFAULT, []),
        ("git commit -m x", _DEFAULT, []),
    ]
    for command, default, expected in cases:
        got = [(c["repo"], c["pr"], c["skip"]) for c in _PD._parse_merge_commands(command, default)]
        assert got == expected, f"{command!r} (default={default!r}): got {got}, expected {expected}"


# -- the precision gate: what counts as "landed" --

def _landing(proc_or_exc, repo="o/p", pr=5):
    def run(args, timeout=30):
        if isinstance(proc_or_exc, Exception):
            raise proc_or_exc
        return proc_or_exc
    with patch.object(_PD, "run_gh", run):
        return _PD._merged_pr_landing(repo, pr)


def test_merged_pr_landing_accepts_only_a_merged_pr_with_a_sha():
    ok = _FakeProc(0, _pull_json(merged=True, sha=_MERGE_SHA))
    assert _landing(ok) == (_MERGE_SHA, "merged"), "the control: a merged PR must be accepted"
    # the base branch is NOT gated: split repos merge feature PRs into an auto-deploying integration branch
    dev = _FakeProc(0, _pull_json(merged=True, sha=_MERGE_SHA, base_ref="develop"))
    assert _landing(dev) == (_MERGE_SHA, "merged"), "a merge into a non-default base must register"
    refused = [
        # an OPEN PR carries the trial-merge sha: merge_commit_sha alone is NOT evidence
        (_FakeProc(0, _pull_json(merged=False, sha=_TRIAL_SHA)), "not-merged"),
        (_FakeProc(0, _pull_json(merged=True, sha=None)), "no-merge-sha"),
        (_FakeProc(0, _pull_json(merged=True, sha="abc123")), "no-merge-sha"),
        (_FakeProc(0, _pull_json(merged=True, sha=_MERGE_SHA.upper())), "no-merge-sha"),
        # guard-3098: gh prints a 404 BODY on stdout; a non-empty stdout is not a hit
        (_FakeProc(0, '{"message":"Not Found","status":"404"}'), "not-merged"),
        (_FakeProc(1, ""), "gh-unusable"),
        (_FakeProc(0, "not json"), "unparseable"),
        (_FakeProc(0, "[]"), "not-merged"),
        (OSError("no gh"), "gh-error"),
    ]
    for proc, why in refused:
        got = _landing(proc)
        assert got == (None, why), f"expected (None, {why!r}), got {got}"


# -- the subcommand --

def test_register_merge_records_the_merge_commit_and_dedups():
    with tempfile.TemporaryDirectory() as td:
        d = _fake_gh(Path(td), _merged_218())
        store = Path(td) / "pd.yaml"
        argv = ["register-merge", "--command=gh pr merge 218 --merge", "--repo", "owner/prod",
                "--goal-id", "g-1", "--dir", "/work/prod"]
        r = _tracker(store, *argv, env=_gh_env(d))
        assert r.returncode == 0, r.stderr
        report = json.loads(r.stdout)
        assert report["registered"] == [{"repo": "owner/prod", "pr": 218, "sha": _MERGE_SHA, "added": True}], report
        rows = json.loads(_tracker(store, "list", "--json").stdout)
        assert len(rows) == 1, rows
        e = rows[0]
        assert (e["repo"], e["sha"], e["goal_id"], e["dir"]) == ("owner/prod", _MERGE_SHA, "g-1", "/work/prod"), e
        assert (e["via"], e["pr"]) == ("pr-merge", 218), e
        # the same merge reported twice for the same goal is one obligation
        again = json.loads(_tracker(store, *argv, env=_gh_env(d)).stdout)
        assert again["registered"][0]["added"] is False, again
        assert len(json.loads(_tracker(store, "list", "--json").stdout)) == 1


def test_register_merge_keeps_dir_only_for_the_repo_the_command_ran_in():
    with tempfile.TemporaryDirectory() as td:
        d = _fake_gh(Path(td), {"owner/prod#218": _pull_json(merged=True, sha=_MERGE_SHA),
                                "other/svc#7": _pull_json(merged=True, sha="e" * 40)})
        store = Path(td) / "pd.yaml"
        _tracker(store, "register-merge", "--command=gh pr merge 218 --merge; gh pr merge 7 -R other/svc",
                 "--repo", "owner/prod", "--dir", "/work/prod", env=_gh_env(d))
        dirs = {e["repo"]: e["dir"] for e in json.loads(_tracker(store, "list", "--json").stdout)}
        assert dirs == {"owner/prod": "/work/prod", "other/svc": ""}, dirs


def test_register_merge_fail_open_without_a_store():
    env = {k: v for k, v in os.environ.items() if k != "MIND_AGENT"}
    env["STORAGE_BACKEND"] = "local"
    r = subprocess.run([sys.executable, str(TRACKER), "register-merge", "--command=gh pr merge 5"],
                       capture_output=True, text=True, timeout=30, env=env)
    assert r.returncode == 0 and json.loads(r.stdout) == {"registered": [], "skipped": []}, r


def test_register_merge_spends_one_gh_budget_across_all_its_candidates():
    """The hook is killed at its 10 s registry timeout, so the gh time of ONE command is a single
    budget shared by every merge in it (g-115-6625: three merges against a 6 s-per-call gh were
    killed at 10.0 s with 1 registered). The merge that runs out of time is reported, not run."""
    seen = []
    # One call fits the budget with 0.2 s to spare (so scheduler jitter cannot starve the second
    # call), and the 0.2 s that remain are shorter than a call (so the second one is cut off).
    call_s, budget_s = 0.4, 0.6

    def slow_gh(args, timeout=30):
        seen.append(round(timeout, 2))
        if timeout < call_s:   # a real timeout overshoots a little: the kill and the wait take time
            time.sleep(timeout + 0.05)
            raise subprocess.TimeoutExpired(args, timeout)
        time.sleep(call_s)
        return _FakeProc(0, _pull_json(merged=True, sha="%040d" % len(seen)))

    with tempfile.TemporaryDirectory() as td:
        args = SimpleNamespace(store=str(Path(td) / "pd.yaml"), agent=None, repo="owner/prod",
                               goal_id="g-1", dir="",
                               command="gh pr merge 1; gh pr merge 2; gh pr merge 3")
        buf = io.StringIO()
        t0 = time.monotonic()
        with patch.object(_PD, "run_gh", slow_gh), patch.object(_PD, "_MERGE_GH_TIMEOUT", budget_s), \
                contextlib.redirect_stdout(buf):
            rc = _PD.cmd_register_merge(args)
        elapsed = time.monotonic() - t0
    report = json.loads(buf.getvalue())
    assert rc == 0, report
    assert [r["pr"] for r in report["registered"]] == [1], report
    assert [(s["pr"], s["why"]) for s in report["skipped"]] == [(2, "gh-error"), (3, "out-of-time")], report
    assert len(seen) == 2 and seen[1] < seen[0], f"the second call must get the REMAINING budget: {seen}"
    assert elapsed < 1.0, f"three merges spent {elapsed:.2f}s against a {budget_s}s budget (3 whole calls = 1.2s)"


# -- the hook, end to end through the real script --

def test_hook_registers_on_gh_pr_merge_of_a_merged_pr():
    """HALF 2 of , and the POSITIVE CONTROL for every absence below."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_mind_repo(Path(td))
        prod = _setup_product_repo(Path(td))
        _seed_in_flight(repo, "zeta", "sess-merge-1", "g-115-6625-t")
        d = _fake_gh(Path(td), _merged_218())
        r = _run_hook(repo, _payload("gh pr merge 218 --merge", prod, sid="sess-merge-1"),
                      MIND_AGENT="zeta", **_gh_env(d))
        assert r.returncode == 0, f"crashed: {r.stderr!r}"
        rows = _entries(repo)
        assert len(rows) == 1, f"merge not registered; gh calls={_gh_calls(d)} rows={rows}"
        e = rows[0]
        assert (e["repo"], e["sha"], e["goal_id"]) == ("owner/prod", _MERGE_SHA, "g-115-6625-t"), e
        # git-bash hands a Windows python the folder in its drive spelling
        assert (e["via"], e["pr"], _to_bash_path(e["dir"])) == ("pr-merge", 218, _to_bash_path(prod)), e


def test_hook_registers_nothing_for_an_open_pr_but_does_consult_gh():
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_mind_repo(Path(td))
        prod = _setup_product_repo(Path(td))
        d = _fake_gh(Path(td), {"owner/prod#219": _pull_json(merged=False, sha=_TRIAL_SHA)})
        r = _run_hook(repo, _payload("gh pr merge 219 --merge", prod), MIND_AGENT="zeta", **_gh_env(d))
        assert r.returncode == 0
        assert _gh_calls(d) == ["api repos/owner/prod/pulls/219"], "the PR was never asked about"
        assert _entries(repo) == [], "an unmerged PR's trial-merge sha must never be registered"


def test_hook_registers_a_merge_into_an_integration_branch():
    """Split repos merge feature PRs into an unprotected integration branch that auto-deploys:
    across 13 such repos (the last 60 merged PRs of each, 520 in all) 342 did not target the
    default branch. Gating on the default branch (the push path's rule) skips that whole flow."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_mind_repo(Path(td))
        prod = _setup_product_repo(Path(td))
        d = _fake_gh(Path(td), {"owner/prod#218": _pull_json(merged=True, sha=_MERGE_SHA,
                                                             base_ref="develop", default_branch="main")})
        _run_hook(repo, _payload("gh pr merge 218 --merge", prod), MIND_AGENT="zeta", **_gh_env(d))
        assert [e["sha"] for e in _entries(repo)] == [_MERGE_SHA], _entries(repo)


def test_hook_does_not_ask_gh_about_an_auto_merge_or_a_guessed_repo():
    """--auto queues the merge (nothing landed yet); `--repo $R` names a repo only the shell knows.
    Registering either would be a guess, and the cwd repo's PR 218 here IS merged, so a guess shows."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_mind_repo(Path(td))
        prod = _setup_product_repo(Path(td))
        d = _fake_gh(Path(td), _merged_218())
        for cmd in ("gh pr merge 218 --auto --merge", "gh pr merge 218 --repo $R --merge",
                    'echo "gh pr merge 218 --merge"'):
            r = _run_hook(repo, _payload(cmd, prod), MIND_AGENT="zeta", **_gh_env(d))
            assert r.returncode == 0
        assert _gh_calls(d) == [], f"gh was consulted for a command that nominates nothing: {_gh_calls(d)}"
        assert _entries(repo) == []


def test_hook_registers_each_merge_in_a_compound_command():
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_mind_repo(Path(td))
        prod = _setup_product_repo(Path(td))
        d = _fake_gh(Path(td), {"owner/prod#87": _pull_json(merged=True, sha="a" * 40),
                                "owner/prod#88": _pull_json(merged=True, sha="b" * 40)})
        _run_hook(repo, _payload("gh pr merge 87 --merge && gh pr merge 88 --merge", prod),
                  MIND_AGENT="zeta", **_gh_env(d))
        assert {e["sha"] for e in _entries(repo)} == {"a" * 40, "b" * 40}


def test_hook_merge_path_is_fail_open_when_gh_fails():
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_mind_repo(Path(td))
        prod = _setup_product_repo(Path(td))
        d = _fake_gh(Path(td), {})   # every PR 404s, rc 1
        r = _run_hook(repo, _payload("gh pr merge 218 --merge", prod), MIND_AGENT="zeta", **_gh_env(d))
        assert r.returncode == 0 and r.stdout == "", (r.returncode, r.stdout, r.stderr)
        assert _gh_calls(d) == ["api repos/owner/prod/pulls/218"] and _entries(repo) == []


def _setup_protected_flow_repo(tmp: Path) -> Path:
    """owner/prod with a local `main` that origin/HEAD names, plus a PR branch one commit ahead."""
    prod = _setup_product_repo(tmp)
    env = _hermetic_env(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")

    def g(*a):
        subprocess.run(["git", "-C", str(prod), *a], env=env, capture_output=True, text=True, timeout=30)

    g("branch", "-M", "main")
    head = subprocess.run(["git", "-C", str(prod), "rev-parse", "HEAD"], env=env,
                          capture_output=True, text=True, timeout=30).stdout.strip()
    g("update-ref", "refs/remotes/origin/main", head)
    g("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    g("checkout", "-q", "-b", "feature/x")
    (prod / "g.txt").write_text("y\n")
    g("add", ".")
    g("commit", "-q", "-m", "work")
    return prod


def test_protected_branch_flow_registers_at_the_merge_and_never_at_the_branch_push():
    """The whole branch -> PR -> merge flow through the real hook: pushing the PR branch registers
    nothing (it never deploys), and merging the PR registers exactly the merge commit."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_mind_repo(Path(td))
        prod = _setup_protected_flow_repo(Path(td))
        d = _fake_gh(Path(td), _merged_218())
        _seed_in_flight(repo, "zeta", "sess-flow-1", "g-115-6625-t")
        pd = _to_bash_path(prod)
        _run_hook(repo, _payload(f"git -C {pd} push origin feature/x", prod, sid="sess-flow-1"),
                  MIND_AGENT="zeta", **_gh_env(d))
        assert _entries(repo) == [], "a push of the PR branch must not register (check: no phantom entry)"
        subprocess.run(["git", "-C", str(prod), "checkout", "-q", "main"], env=_hermetic_env(),
                       capture_output=True, timeout=30)
        _run_hook(repo, _payload("gh pr merge 218 --merge", prod, sid="sess-flow-1"),
                  MIND_AGENT="zeta", **_gh_env(d))
        rows = _entries(repo)
        assert [(e["sha"], e["goal_id"]) for e in rows] == [(_MERGE_SHA, "g-115-6625-t")], rows


def test_dry_run_push_no_longer_ends_the_hook_before_a_merge_in_the_same_command():
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_mind_repo(Path(td))
        prod = _setup_product_repo(Path(td))
        d = _fake_gh(Path(td), _merged_218())
        pd = _to_bash_path(prod)
        _run_hook(repo, _payload(f"git -C {pd} push --dry-run; gh pr merge 218 --merge", prod),
                  MIND_AGENT="zeta", **_gh_env(d))
        rows = _entries(repo)
        assert [e["sha"] for e in rows] == [_MERGE_SHA], f"the dry-run push must add nothing: {rows}"


def test_hook_hot_path_spawns_no_python_for_unrelated_commands():
    """The hook runs on EVERY Bash call (). The raw pre-filter is the whole budget: a command with
    neither token must leave before the first python3, and the merge token must get past it."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_mind_repo(Path(td))
        prod = _setup_product_repo(Path(td))
        shim = Path(td) / "logshim"
        shim.mkdir()
        # On Windows _paths.sh puts the project's own .python-shim before everything on PATH
        for py in (shim / "python3", repo / "core" / "scripts" / ".python-shim" / "python3"):
            py.write_text('#!/usr/bin/env bash\necho "$1" >> "$PYLOG"\n' f'exec "{sys.executable}" "$@"\n')
            py.chmod(0o755)
        log = Path(td) / "py.log"
        env = {"PYLOG": str(log), "PATH": str(shim) + os.pathsep + os.environ["PATH"],
               **_gh_env(_fake_gh(Path(td), {}))}   # the merge control must not reach the real gh

        def spawns(cmd):
            log.write_text("")
            _run_hook(repo, _payload(cmd, prod), MIND_AGENT="zeta", **env)
            return len([l for l in log.read_text().splitlines() if l.strip()])

        for cmd in ("ls -la", "git status", "gh pr view 218", "gh pr list --state merged"):
            assert spawns(cmd) == 0, f"{cmd!r} reached python3: the hot-path pre-filter is gone"
        assert spawns("gh pr merge 218 --merge") >= 1, "control: the merge token never got past the pre-filter"


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))


# ── : a rebased-away sha is retired BEFORE the deploy-verify poll ──

def _real_repo_with_commit(td):
    import subprocess as sp
    r = Path(td) / "r"
    r.mkdir()
    for c in (["init", "-q"], ["config", "user.email", "t@e"], ["config", "user.name", "t"],
              ["commit", "-q", "--allow-empty", "-m", "x"]):
        sp.run(["git", "-C", str(r), *c], check=True, capture_output=True)
    sha = sp.run(["git", "-C", str(r), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    return r, sha


def _resolve_with_dir(store, repo, sha, d, absent, dv_calls):
    def _runner(cmd, *a, **k):
        if "deploy-verify" in " ".join(map(str, cmd)):
            dv_calls.append(cmd)
        return _real_run(cmd, *a, **k)
    args = SimpleNamespace(repo=repo, sha=sha, dir=str(d), timeout_mins=None,
                           subprocess_timeout=None, store=str(store), agent=None)
    buf = io.StringIO()
    with patch.object(_PD, "_sha_absent_from_origin", lambda r, s: absent), \
            patch.object(_PD.subprocess, "run", _runner), contextlib.redirect_stdout(buf):
        rc = _PD.cmd_resolve(args)
    line = [l for l in buf.getvalue().splitlines() if l.strip().startswith("{")][-1]
    return rc, json.loads(line)


import subprocess as _sp_real
_real_run = _sp_real.run


def test_resolve_retires_a_rebased_away_sha_before_polling_deploy_verify():
    with tempfile.TemporaryDirectory() as td:
        d, sha = _real_repo_with_commit(td)
        store = Path(td) / "pd.yaml"
        _seed_store(store, "o/r", sha)
        calls = []
        rc, out = _resolve_with_dir(store, "o/r", sha, d, absent=True, dv_calls=calls)
        assert rc == 0 and out["cleared"] is True and out.get("retired_via") == "rebased-away", out
        assert calls == [], "deploy-verify was polled for a sha that cannot appear"
        assert sha not in _store_shas(store)


def test_resolve_does_not_retire_early_when_origin_has_the_sha():
    """Control: the local clone says unpushed but GitHub knows the sha (a push whose remote ref was not
    fetched): the early retire must not fire, so deploy-verify runs."""
    with tempfile.TemporaryDirectory() as td:
        d, sha = _real_repo_with_commit(td)
        store = Path(td) / "pd.yaml"
        _seed_store(store, "o/r", sha)
        calls = []
        try:
            _resolve_with_dir(store, "o/r", sha, d, absent=False, dv_calls=calls)
        except Exception:
            pass
        assert calls, "deploy-verify must run when origin has the sha"
