"""The CLI mirror of the deferred-outcomes gate (), driven end to end.

core/scripts/aspirations.py cmd_update_goal is the CLI twin of the daemon's update_goal
(mind_api/tests/test_update_goal_deferred_outcomes.py pins the live half). Both call
gates.deferred_outcomes; this file pins that the CLI really does, with the real script, a
hermetic world and the exit code an operator sees. A CLI-only fix is inert in production
(the daemon is the live path) and a daemon-only fix leaves the CLI open (guard-742, guard-2323).

Every refusal is paired with a control on the same fixture that must pass: "exit 1" is also
what an argparse error, a missing file or a traceback produces, so each refusal asserts the
gate's own text as well (guard-1641).

Hermetic: MIND_WORLD and MIND_AGENT_DIR point at tmp dirs and STORAGE_BACKEND is pinned to
local (guard-955: an own-cloud box derives the store key from the customer prefix, not the tmp
path, so an unpinned subprocess write would land in the PRODUCTION store).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
ASP_PY = CORE_SCRIPTS / "aspirations.py"

GID = "g-115-90"


def _entry(**over):
    e = {"from_goal": "g-377-07", "outcome_index": 2, "text": "the live run reads the withhold line",
         "deferred_at": "2026-09-26T15:17:31", "deferred_by": "alpha"}
    e.update(over)
    return e


MET = {"disposition": "met", "evidence": "87/537 = 16.2 %. Source: msg-20260930-040549"}


def _write(path: Path, records) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec) + "\n")


def _seed(tmp: Path, **goal_over) -> None:
    goal = {"id": GID, "title": "carrier", "description": "", "status": "pending",
            "priority": "MEDIUM", **goal_over}
    (tmp / "meta").mkdir(parents=True, exist_ok=True)
    _write(tmp / "world" / "aspirations.jsonl",
           [{"id": "asp-115", "title": "t", "status": "active", "goals": [goal]}])
    _write(tmp / "agent" / "aspirations.jsonl",
           [{"id": "asp-001", "title": "t", "status": "active", "goals": []}])


def _run(tmp: Path, field: str, value: str):
    """Drive the real CLI update-goal. --override-uncommitted is not a workaround: the close
    path also runs gates.uncommitted_work, which inspects the REAL repo working tree and not this
    test's tmp world, so without it these cases pass or fail by whether the repo is dirty.
    It is scoped to that one gate; the gate under test still runs for real."""
    env = dict(os.environ)
    env.update({"STORAGE_BACKEND": "local", "MIND_WORLD": str(tmp / "world"),
                "MIND_META": str(tmp / "meta"), "MIND_AGENT": "alpha",
                "MIND_AGENT_DIR": str(tmp / "agent")})
    return subprocess.run(
        [sys.executable, str(ASP_PY), "--source", "world", "update-goal", GID, field, value,
         "--override-uncommitted", "hermetic deferred-outcomes test; repo dirtiness is unrelated"],
        capture_output=True, text=True, env=env, cwd=str(PROJECT_ROOT), timeout=120)


def _stored(tmp: Path) -> dict:
    for line in (tmp / "world" / "aspirations.jsonl").read_text(encoding="utf-8").splitlines():
        for g in json.loads(line).get("goals", []):
            if g["id"] == GID:
                return g
    raise AssertionError("goal vanished from the tmp world")


def _blob(res) -> str:
    return (res.stdout or "") + (res.stderr or "")


def _refused_by_the_gate(res, text: str, why: str) -> None:
    assert res.returncode == 1, f"{why}: expected the gate's exit 1, got {res.returncode}\n{_blob(res)[-1500:]}"
    assert text in _blob(res), f"{why}: exit 1 but not this gate's refusal\n{_blob(res)[-1500:]}"


class TestClose:
    def test_a_carrier_with_an_unaddressed_entry_cannot_close(self, tmp_path):
        _seed(tmp_path, deferred_outcomes=[_entry()])
        res = _run(tmp_path, "status", "completed")
        _refused_by_the_gate(res, "unaddressed entry of 1", "unaddressed entry")
        assert _stored(tmp_path)["status"] == "pending", "a refusal must not change the record"

    def test_a_goal_with_nothing_deferred_to_it_closes(self, tmp_path):
        _seed(tmp_path)  # the control: the same goal, no field
        res = _run(tmp_path, "status", "completed")
        assert res.returncode == 0, _blob(res)[-1500:]
        assert _stored(tmp_path)["status"] == "completed"

    def test_an_empty_list_closes(self, tmp_path):
        _seed(tmp_path, deferred_outcomes=[])
        assert _run(tmp_path, "status", "completed").returncode == 0

    def test_the_close_passes_once_every_entry_has_its_disposition(self, tmp_path):
        _seed(tmp_path, deferred_outcomes=[_entry(), _entry(from_goal="g-377-12", outcome_index=1)])
        _refused_by_the_gate(_run(tmp_path, "status", "completed"), "unaddressed entries of 2", "two entries")
        both = [_entry(**MET), _entry(from_goal="g-377-12", outcome_index=1,
                                      disposition="re-deferred", re_deferred_to="g-377-77")]
        res = _run(tmp_path, "deferred_outcomes", json.dumps(both))
        assert res.returncode == 0, _blob(res)[-1500:]
        assert _stored(tmp_path)["deferred_outcomes"] == both
        res = _run(tmp_path, "status", "completed")
        assert res.returncode == 0, _blob(res)[-1500:]
        assert _stored(tmp_path)["status"] == "completed"


class TestWrite:
    def test_a_malformed_entry_is_refused_and_nothing_lands(self, tmp_path):
        _seed(tmp_path)
        res = _run(tmp_path, "deferred_outcomes", json.dumps([_entry(dispostion="met")]))
        _refused_by_the_gate(res, "deferred_outcomes write", "typo key")
        assert "deferred_outcomes" not in _stored(tmp_path)
        ok = _run(tmp_path, "deferred_outcomes", json.dumps([_entry()]))  # control: the same entry, spelled right
        assert ok.returncode == 0, _blob(ok)[-1500:]
        assert _stored(tmp_path)["deferred_outcomes"] == [_entry()]

    def test_a_list_that_drops_an_entry_is_refused(self, tmp_path):
        keep, drop = _entry(), _entry(from_goal="g-377-12", outcome_index=1)
        _seed(tmp_path, deferred_outcomes=[keep, drop])
        res = _run(tmp_path, "deferred_outcomes", json.dumps([keep]))
        _refused_by_the_gate(res, "never removed", "dropped entry")
        assert _stored(tmp_path)["deferred_outcomes"] == [keep, drop]
        ok = _run(tmp_path, "deferred_outcomes", json.dumps([keep, drop, _entry(from_goal="g-377-15")]))
        assert ok.returncode == 0, _blob(ok)[-1500:]  # control: appending keeps every entry

    def test_the_field_is_registered_so_the_unknown_field_gate_lets_it_in(self, tmp_path):
        _seed(tmp_path)
        res = _run(tmp_path, "deferred_outcomes", json.dumps([_entry()]))
        assert "unknown_goal_field" not in _blob(res) and res.returncode == 0, _blob(res)[-1500:]
