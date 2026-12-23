""": a checkout with no agent config gets a throwaway AGENT/META/WORLD tier at conftest import.

A fresh clone, a promotion-verification worktree and a CI runner have no
agents/<name>/local-paths.conf, so _paths.META_DIR / WORLD_DIR are None, and one module that
joins them at import aborts collection of the whole run. With no agent bound, AGENT_DIR is None
too, and every module that calls assert_agent_dir() at import fails to collect. _bare_checkout_tier provisions a
throwaway tier from each conftest, and only then. Two layers pin it, because the claim has two
halves and each fails alone:

  UNIT        the helper's decisions: who is provisioned, once per process, loud when the seed
              fails, and a probe that fails reads as configured. A fake _paths and stubbed
              children keep each case independent of the box that runs it.
  END-TO-END  the REAL conftest of each test tree imported in a CHILD process inside a project
              copy that has no agent config. An import-time decision is observable no other way
              (guard-2337: the parent's conftest ran long before any test body), and this is
              the half that goes red when a conftest stops calling the helper.
"""
import json
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

import _bare_checkout_tier as bct
from _hermetic_env import hermetic_env

REPO = Path(__file__).resolve().parents[3]
TREES = {"core": "core/scripts/tests", "mind_api": "mind_api/tests"}

# What a project copy needs for a conftest to import and a tier to be probed and seeded.
_COPIED = (
    "core/scripts/_paths.py",
    "core/scripts/_path_helpers.py",
    "core/scripts/meta-init.py",
    "core/config/meta.yaml",
    "core/scripts/tests/_bare_checkout_tier.py",
    "core/scripts/tests/conftest.py",
    "mind_api/tests/conftest.py",
)

# Imports a tree's REAL conftest, then does what the six failing modules did at import.
_CHILD = """
import json, os, sys
sys.path.insert(0, sys.argv[1])
import conftest
sys.path.insert(0, os.path.join(sys.argv[2], "core", "scripts"))  # as a test module does for itself
import _paths
import _bare_checkout_tier as tier
meta, world, agent = _paths.META_DIR, _paths.WORLD_DIR, _paths.AGENT_DIR
meta / "strategy.yaml", world / "state.yaml", agent / "session"
_paths.assert_agent_dir("bare-checkout-child")  # what wm.py and its siblings do at import
print(json.dumps({
    "meta": str(meta), "world": str(world), "agent": str(agent),
    "root": str(tier._ROOT) if tier._ROOT else None,
    "seeded": (meta / "goal-selection-strategy.yaml").is_file(),
    "initialized": (meta / ".initialized").is_file(),
    "env": [k for k in ("MIND_META", "MIND_WORLD", "MIND_AGENT", "MIND_AGENT_DIR") if k in os.environ],
}))
"""


def _project(root, configured=False):
    """A copy of just enough of the repo to import a conftest, with NO agent config.

    configured=True adds the .mind-data/ tier, the resolver's own marker of a configured one."""
    for rel in _COPIED:
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / rel, dest)
    if configured:
        (root / ".mind-data" / "world").mkdir(parents=True)
        (root / ".mind-data" / "meta").mkdir(parents=True)
    return root


def _import_conftest(project, tree, extra_env=None):
    proc = subprocess.run(
        [sys.executable, "-c", _CHILD, str(project / TREES[tree]), str(project)],
        env={**hermetic_env(), **(extra_env or {})}, cwd=str(project), capture_output=True, text=True, timeout=300,
    )
    assert proc.returncode == 0, f"{tree} conftest child failed rc={proc.returncode}\n{proc.stdout}\n{proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


# ---------------------------------------------------------------- unit


@pytest.fixture
def helper(monkeypatch):
    """The helper in a pristine process: no root yet, a fake _paths, atexit captured."""
    exits = []
    fake = types.SimpleNamespace(AGENT_DIR=None, META_DIR=None, WORLD_DIR=None)
    monkeypatch.setattr(bct, "_ROOT", None)
    monkeypatch.setattr(bct, "atexit", types.SimpleNamespace(register=lambda fn, *a, **k: exits.append((fn, a, k))))
    monkeypatch.setitem(sys.modules, "_paths", fake)
    try:
        yield types.SimpleNamespace(paths=fake, exits=exits)
    finally:
        for fn, a, k in exits:
            fn(*a, **k)  # no case leaves its throwaway root behind


def _unresolved(*tiers):
    return lambda environ: set(tiers)


def test_a_configured_checkout_is_untouched(helper, monkeypatch):
    monkeypatch.setattr(bct, "_unresolved_tiers", _unresolved())
    monkeypatch.delitem(sys.modules, "_paths")  # a configured box must not even import it
    assert bct.install_if_unconfigured({}) is None
    assert bct._ROOT is None and helper.exits == []
    assert "_paths" not in sys.modules


def test_an_unconfigured_checkout_gets_a_seeded_throwaway_tier(helper, monkeypatch):
    monkeypatch.setattr(bct, "_unresolved_tiers", _unresolved("agent", "meta", "world"))
    env_before = dict(os.environ)
    root = bct.install_if_unconfigured(hermetic_env())
    assert dict(os.environ) == env_before  # the tier travels on _paths alone, never on an env var
    assert root.name.startswith(bct.ROOT_PREFIX) and root.is_dir()
    assert helper.paths.META_DIR == root / "meta" and helper.paths.WORLD_DIR == root / "world"
    assert helper.paths.AGENT_DIR == root / "agent"
    assert (root / "world").is_dir() and (root / "agent").is_dir()
    assert (root / "meta" / ".initialized").is_file()
    assert "weights" in (root / "meta" / "goal-selection-strategy.yaml").read_text(encoding="utf-8")
    (fn, a, k), = helper.exits  # exactly one cleanup is registered, and it removes the root
    fn(*a, **k)
    assert not root.exists()


def test_only_the_unresolved_tier_is_replaced(helper, monkeypatch):
    configured_meta = Path("/configured/meta")
    helper.paths.META_DIR = configured_meta
    monkeypatch.setattr(bct, "_unresolved_tiers", _unresolved("world"))
    seeded = []
    monkeypatch.setattr(bct, "_seed_meta", lambda *a: seeded.append(a))
    root = bct.install_if_unconfigured({})
    assert helper.paths.META_DIR == configured_meta
    assert helper.paths.WORLD_DIR == root / "world"
    assert not (root / "meta").exists() and seeded == []


def test_a_bound_agent_is_never_replaced(helper, monkeypatch):
    """A .mind-data box with its tiers resolved but no agent bound gets the agent tier alone."""
    bound_meta, bound_world = Path("/configured/meta"), Path("/configured/world")
    helper.paths.META_DIR, helper.paths.WORLD_DIR = bound_meta, bound_world
    monkeypatch.setattr(bct, "_unresolved_tiers", _unresolved("agent"))
    root = bct.install_if_unconfigured({})
    assert helper.paths.AGENT_DIR == root / "agent" and (root / "agent").is_dir()
    assert (helper.paths.META_DIR, helper.paths.WORLD_DIR) == (bound_meta, bound_world)
    assert not (root / "meta").exists() and not (root / "world").exists()


def test_one_root_per_process_and_the_seed_runs_once(helper, monkeypatch):
    monkeypatch.setattr(bct, "_unresolved_tiers", _unresolved("meta", "world"))
    seeded = []
    monkeypatch.setattr(bct, "_seed_meta", lambda meta_dir, environ: seeded.append(meta_dir))
    first = bct.install_if_unconfigured({})
    second = bct.install_if_unconfigured({})  # the second conftest of the same pytest process
    assert first == second
    assert len(helper.exits) == 1 and seeded == [first / "meta"]


def test_a_failed_seed_is_loud_leaves_no_tier_and_is_retried(helper, monkeypatch):
    monkeypatch.setattr(bct, "_unresolved_tiers", _unresolved("meta"))
    failed = types.SimpleNamespace(returncode=3, stdout="", stderr="meta-init exploded")
    monkeypatch.setattr(bct, "subprocess", types.SimpleNamespace(run=lambda *a, **k: failed))
    with pytest.raises(RuntimeError, match=r"(?s)exited 3.*meta-init exploded"):
        bct.install_if_unconfigured({})
    assert helper.paths.META_DIR is None  # never a tier that looks provisioned and is not
    seeded = []
    monkeypatch.setattr(bct, "_seed_meta", lambda meta_dir, environ: seeded.append(meta_dir))
    root = bct.install_if_unconfigured({})  # a retry seeds again instead of trusting the half-made dir
    assert seeded == [root / "meta"] and helper.paths.META_DIR == root / "meta"


@pytest.mark.parametrize("how", ["no-interpreter", "timeout", "nonzero-exit", "garbage-output", "empty-output"])
def test_a_probe_that_fails_reads_as_configured(helper, monkeypatch, how):
    def probe(*args, **kwargs):
        if how == "no-interpreter":
            raise OSError("no such interpreter")
        if how == "timeout":
            raise subprocess.TimeoutExpired("probe", 60)
        stdout, rc = {"nonzero-exit": ("", 1), "garbage-output": ("not json\n", 0), "empty-output": ("", 0)}[how]
        return types.SimpleNamespace(returncode=rc, stdout=stdout, stderr="")

    monkeypatch.setattr(bct, "subprocess", types.SimpleNamespace(run=probe, SubprocessError=subprocess.SubprocessError))
    assert bct._unresolved_tiers({}) == set()  # a broken probe must never change a run that works
    assert bct.install_if_unconfigured({}) is None and bct._ROOT is None


def test_the_probe_tells_a_bare_checkout_from_a_configured_one(tmp_path, monkeypatch):
    """Both controls of the one measurement every other case leans on."""
    env = hermetic_env()
    bare = _project(tmp_path / "bare")
    configured = _project(tmp_path / "configured", configured=True)
    monkeypatch.setattr(bct, "_SCRIPTS_DIR", bare / "core" / "scripts")
    assert bct._unresolved_tiers(env) == {"agent", "meta", "world"}
    assert bct._unresolved_tiers({**env, "MIND_META": str(tmp_path / "m")}) == {"agent", "world"}
    assert bct._unresolved_tiers({**env, "MIND_AGENT_DIR": str(tmp_path / "a")}) == {"meta", "world"}
    monkeypatch.setattr(bct, "_SCRIPTS_DIR", configured / "core" / "scripts")
    assert bct._unresolved_tiers(env) == {"agent"}  # tiers resolved, no agent bound
    assert bct._unresolved_tiers({**env, "MIND_AGENT": "alpha"}) == set()


# ---------------------------------------------------------------- end to end


@pytest.fixture(scope="module", params=sorted(TREES))
def bare(request, tmp_path_factory):
    return _import_conftest(_project(tmp_path_factory.mktemp("bare-project")), request.param)


@pytest.fixture(scope="module", params=sorted(TREES))
def configured(request, tmp_path_factory):
    project = _project(tmp_path_factory.mktemp("configured-project"), configured=True)
    return project, _import_conftest(project, request.param, {"MIND_AGENT": "alpha"})


def test_a_bare_checkout_resolves_every_tier_to_one_throwaway_root(bare):
    meta, world, agent = Path(bare["meta"]), Path(bare["world"]), Path(bare["agent"])
    assert meta.parent == world.parent == agent.parent and meta.parent.name.startswith(bct.ROOT_PREFIX)
    assert (meta.name, world.name, agent.name) == ("meta", "world", "agent")


def test_a_bare_checkout_meta_tier_is_seeded(bare):
    assert bare["seeded"] and bare["initialized"]


def test_a_bare_checkout_tier_sets_no_env_var(bare):
    assert bare["env"] == []  # MIND_AGENT and MIND_AGENT_DIR included


def test_a_bare_checkout_root_is_removed_when_the_process_exits(bare):
    assert not Path(bare["root"]).exists()


def test_a_configured_checkout_is_left_alone_by_each_conftest(configured):
    project, out = configured
    assert out["root"] is None
    assert Path(out["meta"]).resolve() == (project / ".mind-data" / "meta").resolve()
    assert Path(out["world"]).resolve() == (project / ".mind-data" / "world").resolve()
    assert Path(out["agent"]).resolve() == (project / "agents" / "alpha").resolve()
