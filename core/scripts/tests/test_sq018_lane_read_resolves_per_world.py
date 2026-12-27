""" outcome 1: the sq-018 lane read asks for an aspiration THE WORLD HOLDS.

The step named one deployment's aspiration id, and a world without it answered 404 on
every spark (191 refused reads over 62 fleet runs), the refusal hidden by `2>/dev/null`.
The step now resolves its aspiration per world. The read moved into
core/scripts/sq018-lane.sh route (LLM-reduction item 319); this runs the step's own
command, lifted from the live handler, against a real daemon over a scratch world and
counts what the daemon's access log recorded: the measurement the goal names, not an
inference from the text. The static twin is `lane_read_resolves_its_aspiration` in
test_sq018_lane_depth_gate_invariants.py. The last test drives the append through the
real goal-field-append.sh against the same daemon.

  arm A  world WITHOUT the upstream id: the step reads the world's own aspiration and
         no read of the upstream id reaches the daemon. The literal pre-fix read in the
         same world is the control: the daemon logs it, refused, so a log that records
         nothing could not have passed this arm.
  arm B  world WITH the upstream id: the step still reads it (nothing changes upstream).
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402
from _daemon_fixture import DaemonFixture  # noqa: E402

REPO = Path(__file__).resolve().parents[3]
# The sq-018 handler, moved out of aspirations-spark/SKILL.md (LLM-reduction item 26).
SKILL = REPO / "core" / "config" / "spark-handlers" / "sq-018.md"
UPSTREAM_ID = "asp-115"
LOCAL_ID = "asp-001"


@pytest.fixture(autouse=True)
def _own_runtime_dir(tmp_path, monkeypatch):
    # The daemon's access log follows RUNTIME_DIR: a run that exports one for every test would
    # share the log, and these tests count its rows ().
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))


def _asp(asp_id: str, title: str) -> dict:
    return {"id": asp_id, "title": title, "status": "active", "priority": "LOW",
            "archived": False, "goals": [],
            "progress": {"completed_goals": 0, "total_goals": 0}}


def _world(tmp_path: Path, *asps: dict) -> Path:
    world = tmp_path / "world"
    world.mkdir()
    (world / "aspirations.jsonl").write_text(
        "".join(json.dumps(a) + "\n" for a in asps), encoding="utf-8")
    return world


def _documented_read_command() -> str:
    """The step 2.5 lane read as the handler prints it."""
    hits = [ln for ln in SKILL.read_text(encoding="utf-8").splitlines()
            if ln.lstrip().startswith("Bash:") and "sq018-lane.sh route" in ln]
    assert len(hits) == 1, f"expected one documented lane read in {SKILL}, found {len(hits)}"
    return hits[0].split("Bash:", 1)[1].strip()


def _run(cmd: str, agent_dir: Path) -> subprocess.CompletedProcess:
    # DaemonFixture has pinned RT_DIR / MIND_WORLD / STORAGE_BACKEND in os.environ, so the
    # wrappers find THIS daemon. The agent queue is pinned empty too: the real one would
    # make the resolver's answer depend on whichever agent runs the test.
    env = os.environ.copy()
    env["MIND_AGENT_DIR"] = str(agent_dir)
    return subprocess.run([BASH, "-c", cmd], cwd=REPO, env=env, capture_output=True,
                          text=True, timeout=120, stdin=subprocess.DEVNULL)


def _reads(df: DaemonFixture, want: int, wait_s: float = 5.0) -> list:
    """(id, status) for every aspirations/read the daemon logged, once `want` rows exist."""
    from mind_api.src import lifecycle
    log = lifecycle.access_log(df.project_root)
    deadline = time.monotonic() + wait_s
    while True:
        rows = []
        if log.is_file():
            for ln in log.read_text(encoding="utf-8").splitlines():
                try:
                    rec = json.loads(ln)
                except ValueError:
                    continue
                url = urlsplit(rec.get("path", ""))
                if url.path == "/v1/aspirations/read":
                    rows.append((parse_qs(url.query).get("id", [""])[0], rec.get("status")))
        if len(rows) >= want or time.monotonic() > deadline:
            return rows
        time.sleep(0.05)


def test_a_world_without_the_upstream_id_never_reads_it(tmp_path):
    world = _world(tmp_path, _asp(LOCAL_ID, "Widget operating rhythm"))
    agent_dir = tmp_path / "agent"
    agent_dir.mkdir()
    with DaemonFixture(world) as df:
        step = _run(_documented_read_command(), agent_dir)
        rows = _reads(df, want=1)
        assert f"TARGET={LOCAL_ID} world" in step.stdout and step.returncode == 0, (
            f"the documented step did not read the world's own aspiration: "
            f"rc={step.returncode} stdout={step.stdout[:200]!r} stderr={step.stderr[:300]!r}")
        assert rows == [(LOCAL_ID, 200)], (
            f"the documented step must read exactly the world's own aspiration; daemon "
            f"logged {rows}")
        assert not [r for r in rows if r[0] == UPSTREAM_ID]

        # Control: the literal pre-fix read, same world, same daemon. It reaches the
        # daemon and is refused, so the zero above was measured on a log that records.
        _run(f"bash core/scripts/aspirations-read.sh --source world --id {UPSTREAM_ID}",
             agent_dir)
        rows = _reads(df, want=2)
        assert [r for r in rows if r[0] == UPSTREAM_ID] == [(UPSTREAM_ID, 404)], (
            f"the pre-fix literal read must be logged once, refused; daemon logged {rows}")


def test_a_world_with_the_upstream_id_still_reads_it(tmp_path):
    world = _world(tmp_path, _asp(UPSTREAM_ID, "Widget recurring upkeep"),
                   _asp(LOCAL_ID, "Widget operating rhythm"))
    agent_dir = tmp_path / "agent"
    agent_dir.mkdir()
    with DaemonFixture(world) as df:
        step = _run(_documented_read_command(), agent_dir)
        rows = _reads(df, want=1)
        assert step.returncode == 0 and f"TARGET={UPSTREAM_ID} world" in step.stdout, (
            f"rc={step.returncode} stdout={step.stdout[:200]!r} stderr={step.stderr[:300]!r}")
        assert rows == [(UPSTREAM_ID, 200)], f"daemon logged {rows}"


def _drain_goal(goal_id: str) -> dict:
    return {"id": goal_id, "title": "Drain the stuck verify-learning check lane",
            "status": "pending", "priority": "HIGH", "category": "framework-hygiene",
            "participants": ["agent"], "created_at": "2026-12-01T00:00:00",
            "origin_signal": "maintain:drain-verify-learning-check-lane-20261201",
            "description": "Batch the open check proposals.",
            "verification": {"outcomes": ["checks added"], "checks": []}}


def test_append_lands_once_through_goal_field_append(tmp_path):
    """The append branch writes through the real goal-field-append.sh: one ADDENDUM block,
    the original description kept, and a retry with the same --from changes nothing."""
    asp = _asp(LOCAL_ID, "Widget operating rhythm")
    asp["goals"] = [_drain_goal("g-001-01")]
    asp["progress"] = {"completed_goals": 0, "total_goals": 1}
    world = _world(tmp_path, asp)
    agent_dir = tmp_path / "agent"
    agent_dir.mkdir()
    cmd = ('bash core/scripts/sq018-lane.sh append --drain g-001-01 --from g-001-99 '
           '--check "asserts the widget table is sorted" --why "catches an unsorted table" '
           '--agent kilo')
    with DaemonFixture(world):
        first = _run(cmd, agent_dir)
        second = _run(cmd, agent_dir)
        read = _run(f"bash core/scripts/aspirations-read.sh --source world --id {LOCAL_ID}",
                    agent_dir)
    assert first.returncode == 0, f"stdout={first.stdout[:400]!r} stderr={first.stderr[:600]!r}"
    assert json.loads(first.stdout)["status"] == "landed"
    assert second.returncode == 0 and json.loads(second.stdout)["status"] == "already_present"
    goal = json.loads(read.stdout[read.stdout.find("{"):])["goals"][0]
    desc = goal["description"]
    assert desc.startswith("Batch the open check proposals.")
    assert desc.count("-- ADDENDUM (kilo, ") == 1
    assert "sq-018 spark on g-001-99) --\nCHECK TO ADD: asserts the widget table is sorted\n" in desc
    assert desc.rstrip().endswith("[appended:sq018-g-001-99]")
