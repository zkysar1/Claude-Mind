"""test_promote_drift_ledger.py: a drift verdict is passed only with a ledger written for it.

promote-to-upstream.sh stops when the target leads on framework content. The switch that
passes the stop, PROMOTE_ALLOW_DRIFT=1, stood in a hop script and carried v2.12.149 past a
verdict nobody had read. So the switch needs PROMOTE_DRIFT_LEDGER, a file that names the
release, the source commit and the target commit. Subprocess tests: what counts is the exit
code and what reached the remote.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
for _p in (str(SCRIPT_DIR.parent), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from test_promote import (  # noqa: E402
    _git,
    _mk_gh_dispatch_shim,
    _mk_target_with_remote,
    _mk_world,
    _no_platform_memo,  # noqa: F401  (autouse)
    _run_promote_pr,
    _setup_promote_source,
    requires_git,
)
from test_promote_confidentiality_gate import (  # noqa: E402
    _leak_into_target,
    _nothing_left_the_machine,
    drift_ledger,
)

SCAN = "confidentiality scan of the planted tree"     # the step after the plant: past the drift gate


def _hop(tmp_path, env_of):
    """A --pr promotion against a target that leads by one file, with the environment env_of(src, tgt) gives."""
    src = _setup_promote_source(tmp_path, "1.0.0")
    world = _mk_world(tmp_path, "frontier")
    tgt, bare = _mk_target_with_remote(tmp_path, "0.0.1")
    _leak_into_target(tgt)
    shim, cap = _mk_gh_dispatch_shim(tmp_path)
    r = _run_promote_pr(src, tgt, world, shim_dir=shim, gh_capture=cap, extra_env=env_of(src, tgt))
    return r.returncode, r.stdout + r.stderr, (cap.read_text(encoding="utf-8") if cap.exists() else ""), bare


def _ledger(tmp_path, change):
    """env_of: the right ledger with change(text, src, tgt) applied to its text."""
    def env_of(src, tgt):
        env = drift_ledger(tmp_path, src, tgt)
        path = Path(env["PROMOTE_DRIFT_LEDGER"])
        path.write_text(change(path.read_text(encoding="utf-8"), src, tgt), encoding="utf-8")
        return env
    return env_of


def _head(repo):
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


BAD = {
    "no-switch": lambda t: lambda s, g: {},
    "switch-alone": lambda t: lambda s, g: {"PROMOTE_ALLOW_DRIFT": "1"},
    "ledger-alone": lambda t: lambda s, g: {"PROMOTE_DRIFT_LEDGER": drift_ledger(t, s, g)["PROMOTE_DRIFT_LEDGER"]},
    "missing-file": lambda t: lambda s, g: {"PROMOTE_ALLOW_DRIFT": "1", "PROMOTE_DRIFT_LEDGER": str(t / "none.md")},
    "empty": lambda t: _ledger(t, lambda x, s, g: ""),
    "other-release": lambda t: _ledger(t, lambda x, s, g: x.replace("v1.0.0", "v1.0.01")),
    "other-source": lambda t: _ledger(t, lambda x, s, g: x.replace(_head(s), "0" * 40)),
    "other-target": lambda t: _ledger(t, lambda x, s, g: x.replace(_head(g), "0" * 40)),
    "short-commits": lambda t: _ledger(t, lambda x, s, g: x.replace(_head(s), _head(s)[:12])),
}


@requires_git
@pytest.mark.parametrize("name", sorted(BAD))
def test_a_drift_verdict_stops_the_hop_without_the_right_ledger(tmp_path, name):
    rc, out, cap, bare = _hop(tmp_path, BAD[name](tmp_path))
    assert rc == 1 and "promotion-preflight DRIFT" in out, out[-3000:]
    assert SCAN not in out, "the hop went on past the drift verdict"
    _nothing_left_the_machine(cap, bare, out)


@requires_git
def test_the_right_ledger_lets_the_hop_go_on(tmp_path):
    rc, out, _cap, _bare = _hop(tmp_path, lambda s, g: drift_ledger(tmp_path, s, g))
    assert "proceeding with the reconcile ledger" in out and SCAN in out, out[-3000:]
    assert rc == 12, "past the drift gate, this target's planted file is stopped by the next one"
