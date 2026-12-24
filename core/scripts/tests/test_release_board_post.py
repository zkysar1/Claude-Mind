"""A release that removes a claim posts the matching release ().

aspirations-claim.sh announces every claim on the coordination board;
aspirations-release.sh wrote the queue only, so each released claim post stayed
unpaired (guard-1610). These tests run the REAL wrappers against a fixture
daemon, read the posts back from the fixture world's board, and feed them to
the REAL consumer, goal-pickup-coordination-check.py, to prove the release
pairs the claim. The other release producers are bound to that consumer in
test_release_announce_pairing.py.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash")
from _daemon_fixture import DaemonFixture  # noqa: E402

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
RELEASE = CORE_SCRIPTS / "aspirations-release.sh"
BOARD_POST = CORE_SCRIPTS / "board-post.sh"
BOARD_READ = CORE_SCRIPTS / "board-read.sh"

AGENT = "alpha"          # the bound agent name (guard-2484)
GOAL_ID = "g-900-9901"   # synthetic, so a stray release finds no live goal
SID = "eeeeeeee-1111-2222-3333-eeeeeeeeeeee"
OTHER_SID = "dddddddd-1111-2222-3333-dddddddddddd"


def _load_consumer():
    spec = importlib.util.spec_from_file_location(
        "goal_pickup_coordination_check_release_post",
        CORE_SCRIPTS / "goal-pickup-coordination-check.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


CONSUMER = _load_consumer()


def _make_world(tmp: Path, holder_sid: str) -> Path:
    goal = {
        "id": GOAL_ID, "title": "Release posts the board line (fixture)",
        "description": "seeded by test_release_board_post",
        "category": "coordination", "status": "pending", "priority": "MEDIUM",
        "blocked_by": [], "participants": ["agent"],
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
        "claimed_by": AGENT, "claimed_by_sid": holder_sid,
        "claimed_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
    }
    asp = {"id": "asp-900", "title": "fixture aspiration", "motivation": "m",
           "scope": "project", "priority": "MEDIUM", "status": "active",
           "created": "2026-07-01T00:00:00", "goals": [goal]}
    world = tmp / "world"
    world.mkdir()
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _env(df: DaemonFixture, role: str = "") -> dict:
    env = os.environ.copy()
    for name in ("BODY_ROLE", "BODY_WM_PATH"):
        env.pop(name, None)  # the running Body's own values must not leak in
    env.update({
        "RT_DIR": str(df.runtime_dir), "MIND_AGENT": AGENT, "MIND_SID": SID,
        "STORAGE_BACKEND": "local", "MIND_WORLD": str(df.world),
        "MIND_META": str(df.project_root / "meta"),
        "MIND_AGENT_DIR": str(df.project_root / "agents" / AGENT),
    })
    if role:
        env["BODY_ROLE"] = role
    return env


def _run(script: Path, *args: str, env: dict, stdin: str | None = None):
    proc = subprocess.run([BASH, script.as_posix(), *args], input=stdin,
                          capture_output=True, text=True, timeout=120, env=env)
    return proc.returncode, proc.stdout, proc.stderr


def _announce_claim(env: dict) -> None:
    """The claim announcement, in the shape aspirations-claim.sh posts it. It is
    also the positive control: a read that finds it can find a release."""
    rc, _, err = _run(BOARD_POST, "--channel", "coordination", "--type", "claim",
                      "--tags", f"claim,{GOAL_ID},{AGENT}", env=env,
                      stdin=f"Claiming {GOAL_ID}: fixture")
    assert rc == 0, err


def _posts(env: dict) -> list:
    """Every coordination post tagged with the goal, read back from the board."""
    rc, out, err = _run(BOARD_READ, "--channel", "coordination", "--json", env=env)
    assert rc == 0, err
    rows = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
    found = [p for p in rows if GOAL_ID in (p.get("tags") or [])]
    assert any(p.get("type") == "claim" for p in found), (
        "the claim announcement is not on the board, so this read proves "
        "nothing about releases: " + out[:500])
    return found


def _releases(posts: list) -> list:
    return [p for p in posts if p.get("type") == "release"]


def _claim_holder(world: Path):
    asp = json.loads((world / "aspirations.jsonl").read_text(encoding="utf-8"))
    return asp["goals"][0].get("claimed_by_sid")


def test_release_posts_one_release_that_pairs_the_claim():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), SID)
        with DaemonFixture(world, agent=AGENT) as df:
            env = _env(df)
            _announce_claim(env)
            time.sleep(1.1)  # board stamps are whole seconds; a same-second claim is kept

            rc, _, err = _run(RELEASE, GOAL_ID, env=env)
            assert rc == 0, err
            assert _claim_holder(world) is None

            posts = _posts(env)
            (release,) = _releases(posts)
            assert release["text"].startswith(f"Releasing {GOAL_ID}: "), release
            assert set(release["tags"]) == {GOAL_ID, AGENT, "coordination"}, release
            assert release.get("session_id") == SID, release

            hits = CONSUMER.classify_board_mentions(GOAL_ID, "bravo", posts)
            live, superseded = CONSUMER.supersede_released_claims(hits)
            assert [h["kind"] for h in superseded] == ["claim"], (live, superseded)
            assert not [h for h in live if h["kind"] == "claim"], live

            rc, _, err = _run(RELEASE, GOAL_ID, env=env)
            assert rc == 0, err
            assert len(_releases(_posts(env))) == 1, "a second release posted again"


def test_a_skipped_worker_release_posts_nothing():
    """A worker never releases another session's claim ()."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), OTHER_SID)
        with DaemonFixture(world, agent=AGENT) as df:
            env = _env(df, role="worker")
            _announce_claim(env)
            rc, _, err = _run(RELEASE, GOAL_ID, env=env)
            assert rc == 0, err
            assert _claim_holder(world) == OTHER_SID, "the skip path did not run"
            assert _releases(_posts(env)) == []


def test_no_announce_releases_without_posting():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), SID)
        with DaemonFixture(world, agent=AGENT) as df:
            env = _env(df)
            _announce_claim(env)
            rc, _, err = _run(RELEASE, GOAL_ID, "--no-announce", env=env)
            assert rc == 0, err
            assert _claim_holder(world) is None, "the release did not happen"
            assert _releases(_posts(env)) == []
