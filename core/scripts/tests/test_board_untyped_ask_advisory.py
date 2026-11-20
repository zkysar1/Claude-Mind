""" — board post-time advisory for an addressed post the sweep will drop as untyped.

insight-trigger-sweep._parse_trigger_msg drops `requires_action_by:<x>` posts that carry no `action_type:` (and no
correction-intent tag). The author used to get no signal at all. Both post paths (board.py, the daemon's
board_write.py) now print one non-blocking advisory, built from peer_surface.untyped_ask_target.

The advisory is pinned here against the sweep's OWN parser, so the two cannot drift: every post that raises it is a
post the sweep drops as untyped, and every post that stays silent is either kept by the sweep or dropped on purpose
for the insight_trigger route (insight-trigger-gate.py), which the advisory deliberately exempts.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "core" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import peer_surface as ps  # noqa: E402
from mind_api.src.endpoints import board_write  # noqa: E402

CH = "coordination"

# (tags, advisory expected)
CASES = [
    (["requires_action_by:foxtrot"], True),                                   # the measured shape
    (["requires_action_by:foxtrot", "severity:informs"], True),
    (["requires_action_by:foxtrot", "action_type:answer-host-probe"], False),  # typed
    (["requires_action_by:foxtrot", "correction"], False),                     # sweep infers the action
    (["requires_action_by:foxtrot", "addendum"], False),
    (["requires_action_by:foxtrot", "insight_trigger"], False),                # gate route, exempt by design
    (["requires_action_by:   "], False),                                       # no target: not addressed
    (["action_type:x"], False),                                                # not addressed
    (["handoff", "g-1-1"], False),
    ([], False),
    (["requires_action_by:foxtrot", "action_type:   "], True),                 # empty type is still untyped
]


def _sweep():
    path = SCRIPTS / "insight-trigger-sweep.py"
    spec = importlib.util.spec_from_file_location("its_untyped_ask_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def sweep():
    return _sweep()


def _msg(tags):
    return {"id": "msg-20261119-000000-alpha-1", "author": "alpha", "tags": tags, "text": "an ask",
            "timestamp": "2026-11-19T00:00:00"}


@pytest.mark.parametrize("tags,expected", CASES)
def test_predicate_matches_the_table(tags, expected):
    assert bool(ps.untyped_ask_target(tags)) is expected, tags


@pytest.mark.parametrize("tags,expected", CASES)
def test_advisory_is_pinned_to_the_sweeps_own_parser(sweep, tags, expected):
    """A post that raises the advisory is EXACTLY a post the sweep drops as untyped; a silent post is not dropped
    for that reason (it is kept, unaddressed, or an insight_trigger the gate owns)."""
    dropped = []
    now = datetime.now()
    sweep._parse_trigger_msg(_msg(tags), CH, now, now, dropped)
    untyped_drop = any("without action_type" in d.get("reason", "") for d in dropped)
    if expected:
        assert untyped_drop, f"advisory fires but the sweep does not drop it as untyped: {tags}"
    elif untyped_drop:
        assert "insight_trigger" in tags, f"sweep drops it as untyped but the advisory is silent: {tags}"


def _daemon_post(world: Path, tags: list):
    class _Paths:
        agent_name = "alpha"

        def __init__(self, w):
            self.world = w

    class _Ctx:
        def __init__(self, w):
            self.paths = _Paths(w)
            self.query = {"channel": CH, "author": "alpha", "tags": ",".join(tags)}
            self.body = b"an ask"
            self.headers = {"x-mind-agent": "alpha"}

    resp = board_write.post(_Ctx(world))
    body = resp.body.decode("utf-8") if isinstance(resp.body, bytes) else str(resp.body)
    return json.loads(body)


def _cli_post(world: Path, meta: Path, tags: list):
    env = dict(os.environ)
    env.update({"MIND_WORLD": str(world), "MIND_META": str(meta), "MIND_AGENT": "alpha",
                "STORAGE_BACKEND": "local"})
    env.pop("MIND_SID", None)
    meta.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, str(SCRIPTS / "board.py"), "post", "--channel", CH, "--author", "alpha"]
    if tags:
        cmd += ["--tags", ",".join(tags)]
    proc = subprocess.run(cmd, input="an ask", text=True, env=env, cwd=str(REPO_ROOT),
                          capture_output=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc


@pytest.mark.parametrize("tags,expected", [
    (["requires_action_by:foxtrot"], True),
    (["requires_action_by:foxtrot", "action_type:answer-host-probe"], False),
])
def test_matched_pair_through_both_post_paths(tmp_path, tags, expected):
    """OUTCOME 1: the same two posts through the CLI and the daemon handler; the post lands either way (rc 0)."""
    marker = "no action_type"
    for name in ("daemon", "cli"):
        world = tmp_path / f"world-{name}"
        (world / "board").mkdir(parents=True)
        if name == "daemon":
            got = _daemon_post(world, tags)
            warned = any(marker in w for w in got.get("warnings", []))
        else:
            proc = _cli_post(world, tmp_path / "meta", tags)
            warned = marker in proc.stderr
        assert warned is expected, (name, tags)
        lines = [ln for f in (world / "board").glob(f"{CH}*.jsonl")
                 for ln in f.read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert len(lines) == 1, f"{name}: the post must land even when it warns"
