"""Throwaway META, WORLD and AGENT tiers for a checkout that has no agent configuration ().

A fresh clone, a promotion-verification worktree and a CI runner have no
agents/<name>/local-paths.conf and no .mind-data/, so _paths resolves META_DIR and
WORLD_DIR to None. Dozens of modules join those two at import
(QUALITY_PATH = META_DIR / "x"); the TypeError is a collection error, and one module
that catches it and calls sys.exit() ends pytest's main loop with an INTERNALERROR. One
unconfigured module therefore aborts collection of the WHOLE run, and every other file
goes without a verdict.

The None case is real by design (the 2026-05-19 hard-cut removed the PROJECT_ROOT
default; guard-551), and dozens of production modules join a tier at import, so the
repair lives here, in the test bootstrap, and touches none of them: when, and only
when, a tier resolves to None, point it at a throwaway directory. The meta tier is
seeded by meta-init.py, the seeder a first boot runs, so a strategy reader finds the
files it needs.

The AGENT tier is the same repair for the same shape. With no agent bound (no
MIND_AGENT and no agents/<name>/local-paths.conf for conftest to default to, which is
every fresh clone), _paths.AGENT_DIR is None and assert_agent_dir() raises at import in
wm.py, background-jobs.py, execution-diary.py, pending-agents.py, curriculum.py and the
other modules that call it. Measured on a fresh clone
(2026-12-18): 143 test files failed collection that way. Production stays strict, as
assert_agent_dir says it must; only the test session gets a throwaway agent directory,
and AGENT_NAME stays None, so nothing pretends a named agent is bound.

THE TIER LIVES ON _paths.META_DIR / WORLD_DIR / AGENT_DIR AND NOWHERE ELSE (the agent
tier never travels on MIND_AGENT_DIR, for the same reason). An env var
(MIND_META / MIND_WORLD) is the other channel and is refused on purpose: conftest pops
it so a launching shell's value never leaks, tests pin that, and under mind_api an env
value outranks the per-test tmp local-paths.conf every daemon fixture isolates through.
The price is stated, not hidden: a CHILD process still resolves no tier, exactly as in
any unconfigured checkout, and a test that needs one passes its own env, as it already
does.

A configured checkout is untouched. Whether a tier is unresolved is asked of the real
resolver in a CHILD process, so a box that is configured keeps its in-process state as it
was: no _paths import, no directory created, nothing set. A probe that fails reads as
configured, because a broken probe must never change a run that works.

Both test trees call install_if_unconfigured() once from conftest.py (core/scripts/tests
and mind_api/tests); one process shares one root.
"""
from __future__ import annotations

import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT_PREFIX = "ayoai-bare-tier-"
_SCRIPTS_DIR = Path(__file__).resolve().parents[1]  # core/scripts

# tier -> the _paths attribute that carries it
_ATTR = {"agent": "AGENT_DIR", "meta": "META_DIR", "world": "WORLD_DIR"}

_PROBE = (
    "import json, sys\n"
    "sys.path.insert(0, {scripts!r})\n"
    "import _paths\n"
    "print(json.dumps({{'agent': _paths.AGENT_DIR is None,\n"
    "                   'meta': _paths.META_DIR is None, 'world': _paths.WORLD_DIR is None}}))\n"
)

_ROOT = None  # the one throwaway root of this process, shared by every conftest that asks


def _unresolved_tiers(environ):
    """The tiers the real resolver leaves None, asked in a child. A failed probe -> none."""
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _PROBE.format(scripts=str(_SCRIPTS_DIR))],
            env=dict(environ), capture_output=True, text=True, timeout=60,
        )
        flags = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.returncode == 0 else {}
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return set()
    return {tier for tier in _ATTR if flags.get(tier)}


def _seed_meta(meta_dir, environ):
    """Seed the meta tier the way a first boot does. Loud on failure: collection would
    abort on the missing seed anyway, and a half-seeded tier fails somewhere far away."""
    env = dict(environ)
    env["MIND_META"] = str(meta_dir)  # the child's env only; this process's is not touched
    env["STORAGE_BACKEND"] = "local"
    proc = subprocess.run(
        [sys.executable, str(_SCRIPTS_DIR / "meta-init.py")],
        env=env, cwd=str(_SCRIPTS_DIR), capture_output=True, text=True, timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"bare-checkout tier: meta-init.py exited {proc.returncode}\n"
            + (proc.stderr or proc.stdout)[-800:]
        )


def _paths_module():
    """The _paths module, imported if nothing has yet. It imports fine with its tiers None."""
    loaded = sys.modules.get("_paths")
    if loaded is not None:
        return loaded
    sys.path.insert(0, str(_SCRIPTS_DIR))
    try:
        import _paths
    finally:
        sys.path.remove(str(_SCRIPTS_DIR))
    return _paths


def install_if_unconfigured(environ=None):
    """Provision a throwaway tier for each of AGENT_DIR / META_DIR / WORLD_DIR that resolves to None.

    Returns the throwaway root, or None when nothing needed provisioning (then nothing
    was created, imported or set).
    """
    global _ROOT
    environ = os.environ if environ is None else environ
    tiers = _unresolved_tiers(environ)
    if not tiers:
        return None
    if _ROOT is None:
        _ROOT = Path(tempfile.mkdtemp(prefix=ROOT_PREFIX))
        atexit.register(shutil.rmtree, str(_ROOT), ignore_errors=True)
    paths = _paths_module()
    for tier in sorted(tiers):
        tier_dir = _ROOT / tier
        tier_dir.mkdir(exist_ok=True)
        if tier == "meta" and not (tier_dir / ".initialized").exists():
            _seed_meta(tier_dir, environ)  # the marker lands only after a seed that worked
            (tier_dir / ".initialized").touch()
        setattr(paths, _ATTR[tier], tier_dir)
    return _ROOT
