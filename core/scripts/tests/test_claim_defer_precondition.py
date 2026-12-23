"""A claim on a deferred goal whose stored gate still holds is refused ().

claim() is the chokepoint under the write lock, but a selector snapshot is stale
by construction: a --top 10 walk measures minutes, so a Body whose walk ranked a
goal BEFORE a release-pair was stored could still claim it AFTER (the g-384-27
shape, replayed by g-353-13713 on 2026-12-14). The endpoint must re-read the
record it is about to change and refuse while the goal's own defer/precondition
gate still holds, with the SAME SSOT predicates the selector and the two defer
sweeps use.

The refusal is typed (defer_or_precondition_unmet) so worker-loop Phase 2 treats
it as a claim conflict (abort the goal, loop to SELECT), and it has an explicit
--allow-deferred override for the reducer. A broken re-check fails open.

Run: py -3 -m pytest core/scripts/tests/test_claim_defer_precondition.py
"""

from __future__ import annotations

import json
import platform
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))
sys.path.insert(0, str(SCRIPT_DIR))

from _daemon_fixture import DaemonFixture  # noqa: E402

SID = "55555555-aaaa-bbbb-cccc-555555555555"
GOAL_ID = "g-302-01"

_ALL_PLATFORMS = ("windows", "linux", "macos")


def _this_platform() -> str:
    s = platform.system()
    if s == "Linux":
        return "linux"
    if s == "Darwin":
        return "macos"
    if s == "Windows":
        return "windows"
    return "unknown"


def _other_platform() -> str:
    me = _this_platform()
    return next(p for p in _ALL_PLATFORMS if p != me)


def _make_world(tmp: Path, **fields) -> Path:
    world = tmp / "world"
    world.mkdir()
    goal = {
        "id": GOAL_ID, "title": "deferred/precondition claim goal",
        "description": "Exercises the claim-time defer/precondition refusal",
        "status": "pending", "priority": "MEDIUM", "blocked_by": [],
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
        "origin_signal": "user_directive", "participants": ["agent"],
    }
    goal.update(fields)
    asp = {
        "id": "asp-302", "title": "deferred/precondition claim regression",
        "motivation": "Test claim() refusal on a still-deferred goal",
        "scope": "project", "priority": "MEDIUM", "status": "active",
        "created": "2026-08-01T00:00:00", "goals": [goal],
    }
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    agent_dir = tmp / "alpha"
    (agent_dir / "session").mkdir(parents=True)
    (agent_dir / "aspirations.jsonl").write_text("", encoding="utf-8")
    (agent_dir / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _claim(port: int, extra: str = "") -> tuple[int, str]:
    url = (f"http://127.0.0.1:{port}/v1/aspirations/claim"
           f"?id={GOAL_ID}&agent=alpha&sid={SID}{extra}")
    req = urllib.request.Request(url, data=b"", method="POST")
    req.add_header("X-Mind-Agent", "alpha")
    req.add_header("X-Mind-Override-All", "test-fixture")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _goal(world: Path) -> dict:
    line = (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines()[0]
    return json.loads(line)["goals"][0]


# --- the  shape: structured defer + still-failing precondition -------

def test_structured_defer_with_unmet_precondition_is_refused():
    """The exact  shape: precondition_unmet defer + failing pc.

    A command_succeeds precondition that invokes platform-check.sh for a platform
    the test box is NOT is a deterministic FAIL (exit 1). Before this change the
    claim returned rc 0 on this record; it must now refuse with a typed 409.
    """
    pc = {"id": "pc-not-this-box", "type": "command_succeeds",
          "command": f"bash core/scripts/platform-check.sh --os {_other_platform()}"}
    fields = {
        "defer_reason": "precondition_unmet:owner stop window holds this goal",
        "defer_reason_set_at": "2026-12-19T00:46:58",
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": [pc]},
    }
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), **fields)
        with DaemonFixture(world, agent="alpha") as df:
            code, body = _claim(df.port, "&start=true")
            assert code == 409 and "defer_or_precondition_unmet" in body, f"{code}: {body}"
            goal = _goal(world)
            assert goal.get("claimed_by") is None, goal
            assert goal.get("claimed_by_sid") is None, goal
            assert goal["status"] == "pending", goal


def test_allow_deferred_override_claims_and_records_the_reason():
    """The reducer's explicit override claims past the refusal."""
    pc = {"id": "pc-not-this-box", "type": "command_succeeds",
          "command": f"bash core/scripts/platform-check.sh --os {_other_platform()}"}
    fields = {
        "defer_reason": "precondition_unmet:owner stop window holds this goal",
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": [pc]},
    }
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), **fields)
        with DaemonFixture(world, agent="alpha") as df:
            code, body = _claim(df.port, "&allow_deferred=owner%20lifted%20the%20gate")
            assert code == 200, f"{code}: {body}"
            assert _goal(world).get("claimed_by_sid") == SID


def test_future_deferred_until_is_refused():
    """A deferred_until in the future is the structural time gate: refuse."""
    fields = {
        "defer_reason": "waiting for the owner's review verdict",
        "deferred_until": "2999-01-01T00:00:00",
    }
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), **fields)
        with DaemonFixture(world, agent="alpha") as df:
            code, body = _claim(df.port, "&start=true")
            assert code == 409 and "defer_or_precondition_unmet" in body, f"{code}: {body}"
            goal = _goal(world)
            assert goal.get("claimed_by") is None, goal
            assert goal["status"] == "pending", goal


def test_past_deferred_until_is_no_gate_and_claims():
    """A PAST deferred_until is not a structural gate: the claim goes through."""
    fields = {
        "defer_reason": "waiting for the owner's review verdict",
        "deferred_until": "2020-01-01T00:00:00",
    }
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), **fields)
        with DaemonFixture(world, agent="alpha") as df:
            code, body = _claim(df.port)
            assert code == 200, f"{code}: {body}"
            assert _goal(world).get("claimed_by") == "alpha"


def test_structured_defer_with_no_preconditions_claims():
    """Vacuous truth: a structured defer with nothing structured to re-measure
    refuses nothing (the precondition-defer-recheck SKIP class stays claimable,
    matching the selector)."""
    fields = {
        "defer_reason": "precondition_unmet:some free-form judgment",
    }
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), **fields)
        with DaemonFixture(world, agent="alpha") as df:
            code, body = _claim(df.port)
            assert code == 200, f"{code}: {body}"
            assert _goal(world).get("claimed_by") == "alpha"


def test_narrative_defer_with_failing_precondition_claims():
    """A NARRATIVE defer (no structured prefix) is not refused by this gate —
    the defer arm that reads it is the selector's, not claim()'s."""
    pc = {"id": "pc-not-this-box", "type": "command_succeeds",
          "command": f"bash core/scripts/platform-check.sh --os {_other_platform()}"}
    fields = {
        "defer_reason": "the owner asked us to hold this until Monday",
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": [pc]},
    }
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), **fields)
        with DaemonFixture(world, agent="alpha") as df:
            code, body = _claim(df.port)
            assert code == 200, f"{code}: {body}"
            assert _goal(world).get("claimed_by") == "alpha"


def test_passing_precondition_with_structured_defer_claims():
    """A structured defer whose stored precondition PASSES is not refused — the
    gate has already been met, so the goal is claimable."""
    pc = {"id": "pc-this-box", "type": "command_succeeds",
          "command": f"bash core/scripts/platform-check.sh --os {_this_platform()}"}
    fields = {
        "defer_reason": "precondition_unmet:was waiting, now satisfied",
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": [pc]},
    }
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), **fields)
        with DaemonFixture(world, agent="alpha") as df:
            code, body = _claim(df.port)
            assert code == 200, f"{code}: {body}"
            assert _goal(world).get("claimed_by") == "alpha"


def test_a_broken_recheck_fails_open(monkeypatch, capsys):
    """A re-check that raises must not wedge the queue: the claim goes through."""
    import importlib
    pc = {"id": "pc-not-this-box", "type": "command_succeeds",
          "command": f"bash core/scripts/platform-check.sh --os {_other_platform()}"}
    fields = {
        "defer_reason": "precondition_unmet:owner stop window",
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": [pc]},
    }
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), **fields)
        with DaemonFixture(world, agent="alpha") as df:
            aw = importlib.import_module("mind_api.src.endpoints.aspirations_write")

            def _broken_recheck(goal):
                raise RuntimeError("re-check broke")

            monkeypatch.setattr(aw, "_claim_defer_precondition_refusal", _broken_recheck)
            code, body = _claim(df.port)
            assert code == 200, f"{code}: {body}"
            assert _goal(world).get("claimed_by") == "alpha"
    assert "defer/precondition re-check failed open" in capsys.readouterr().err