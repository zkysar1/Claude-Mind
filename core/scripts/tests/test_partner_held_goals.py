"""Tests for partner-held-goals.py (claim-conflict gate and select hint).

Every test injects a fake `run` holding a team-state snapshot, so no daemon is read.
"""
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "partner-held-goals.py"
_spec = importlib.util.spec_from_file_location("partner_held_goals", SCRIPT)
phg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(phg)

STATUS = {
    "alpha": {"in_flight": {"goal_id": "g-1-01"}},                       # self
    "bravo": {"in_flight": {"goal_id": "g-2-02"}, "in_flight_bodies": {}},
    "zeta": {"in_flight": None,
             "in_flight_bodies": {"sid-9": {"goal_id": "g-3-03"}, "sid-x": "junk"}},
    "echo": "not a row",
}


@pytest.fixture(autouse=True)
def _agent(monkeypatch):
    monkeypatch.setenv("MIND_AGENT", "alpha")


def fake(status=STATUS, rc=0):
    calls = []

    def run(script, *args, stdin=None):
        calls.append((script,) + args)
        assert (script,) + args == ("team-state-read.sh", "--field", "agent_status", "--json")
        return rc, ("" if rc else json.dumps(status)), ("down" if rc else "")
    run.calls = calls
    return run


def _out(capsys, argv, run, stdin=None, **kw):
    assert phg.main(argv, run=run, stdin=stdin, **kw) == 0
    return json.loads(capsys.readouterr().out)


def test_in_flight_claim_on_a_world_goal_is_held(capsys):
    run = fake()
    r = _out(capsys, ["check", "--goal-id", "g-2-02", "--source", "world"], run)
    assert r == {"held": True, "holder": "bravo", "surface": "in_flight"}
    assert len(run.calls) == 1  # one read for every partner


def test_worker_body_claim_is_held_too(capsys):
    r = _out(capsys, ["check", "--goal-id", "g-3-03", "--source", "cross-agent:zeta"], fake())
    assert r == {"held": True, "holder": "zeta", "surface": "in_flight_bodies.sid-9"}


def test_agent_queue_ids_repeat_so_other_queues_are_not_held(capsys):
    assert _out(capsys, ["check", "--goal-id", "g-2-02", "--source", "agent"], fake())["held"] is False
    assert _out(capsys, ["check", "--goal-id", "g-3-03", "--source", "cross-agent:bravo"],
                fake())["held"] is False


def test_own_claim_is_not_a_partner_claim(capsys):
    assert _out(capsys, ["check", "--goal-id", "g-1-01", "--source", "world"], fake())["held"] is False


def test_filter_drops_only_partner_held_goals(capsys):
    ranked = [{"goal_id": "g-2-02", "source": "world", "score": 9},
              {"goal_id": "g-2-02", "source": "agent", "score": 8},
              {"goal_id": "g-3-03", "source": "cross-agent:zeta", "score": 7},
              {"goal_id": "g-4-04", "source": "world", "score": 6}]
    r = _out(capsys, ["filter"], fake(), stdin=json.dumps(ranked))
    assert [g["goal_id"] + "/" + g["source"] for g in r["kept"]] == ["g-2-02/agent", "g-4-04/world"]
    assert r["dropped"] == [{"goal_id": "g-2-02", "holder": "bravo"},
                            {"goal_id": "g-3-03", "holder": "zeta"}]
    assert r["partner_held_ids"] == ["g-2-02", "g-3-03"]


def test_unreadable_team_state_holds_nothing_back_and_says_so(capsys):
    r = _out(capsys, ["check", "--goal-id", "g-2-02", "--source", "world"], fake(rc=1))
    assert r["held"] is False and "exit 1" in r["error"]
    r = _out(capsys, ["filter"], fake(rc=1), stdin=json.dumps([{"goal_id": "g-2-02", "source": "world"}]))
    assert len(r["kept"]) == 1 and "error" in r


def test_wrapped_agent_status_shape_is_accepted(capsys):
    r = _out(capsys, ["check", "--goal-id", "g-2-02", "--source", "world"],
             fake({"agent_status": STATUS}))
    assert r["holder"] == "bravo"


def test_bad_filter_stdin_is_an_error(capsys):
    r = _out(capsys, ["filter"], fake(), stdin="{}")
    assert r["kept"] is None and "JSON list" in r["error"]


# --- filter --from-walk: the rows the last `pace_forecast.py walk --top N` showed ----------------

def _saved_walk(tmp_path, monkeypatch, rows, top):
    """Save `rows` as this session's last walk --top `top` through the walk's own writer, in a
    temp session dir; return the saved file."""
    import _paths
    import pace_forecast as pf
    sess = tmp_path / "sessions" / "sid-w"
    sess.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(_paths, "agent_session_dir", lambda agent, sid: tmp_path / "sessions" / sid)
    monkeypatch.setenv("MIND_SID", "sid-w")
    pf._save_kept(rows, top)
    return sess / pf.KEPT_ROWS_FILENAME


WALK = [{"goal_id": "g-2-02", "source": "world"}, {"goal_id": "g-4-04", "source": "world"},
        {"goal_id": "g-3-03", "source": "cross-agent:zeta"}]


def test_from_walk_filters_the_rows_the_walk_showed(tmp_path, monkeypatch, capsys):
    """A walk that showed 2 of its 3 kept rows: the filter sees those 2, in its order, with no
    stdin, and drops the partner-held one. The third (held, but past the cut) is not looked at."""
    _saved_walk(tmp_path, monkeypatch, WALK, top=2)
    r = _out(capsys, ["filter", "--from-walk"], fake(), stdin="never read")
    assert [g["goal_id"] for g in r["kept"]] == ["g-4-04"]
    assert r["dropped"] == [{"goal_id": "g-2-02", "holder": "bravo"}]
    assert r["kept"][0]["title"] is None, "the walk's brief row, not the caller's echo"


def test_from_walk_without_a_saved_walk_is_unknown_never_an_empty_list(tmp_path, monkeypatch, capsys):
    """No file, an old one, or one that does not say how many rows it showed: exit 3, nothing on
    stdout and no team-state read, so a missing walk can never read as "no goal is held"."""
    import json as _json
    import pace_forecast as pf
    kept = _saved_walk(tmp_path, monkeypatch, WALK, top=2)

    def ask():
        run = fake()
        rc = phg.main(["filter", "--from-walk"], run=run)
        cap = capsys.readouterr()
        return rc, cap.out, "partner-held-goals: no saved walk (" in cap.err, run.calls

    rc, out, said, calls = ask()
    assert (rc, said, len(calls)) == (0, False, 1) and _json.loads(out)["kept"], "control"
    doc = _json.loads(kept.read_text(encoding="utf-8"))
    kept.write_text(_json.dumps(dict(doc, ts=doc["ts"] - pf.KEPT_ROWS_MAX_AGE_S - 1)), encoding="utf-8")
    assert ask() == (3, "", True, []), "601 s old"
    kept.write_text(_json.dumps(dict(doc, top=None)), encoding="utf-8")
    assert ask() == (3, "", True, []), "a walk that does not say how many rows it showed"
    kept.unlink()
    assert ask() == (3, "", True, []), "no saved walk"


def test_from_walk_takes_an_injected_walk_and_the_stdin_form_is_unchanged(capsys):
    rows = [{"goal_id": "g-3-03", "source": "cross-agent:zeta"}]
    r = _out(capsys, ["filter", "--from-walk"], fake(), walk=lambda: rows)
    assert r["kept"] == [] and r["dropped"] == [{"goal_id": "g-3-03", "holder": "zeta"}]
    r = _out(capsys, ["filter"], fake(), stdin=json.dumps(rows), walk=lambda: 1 / 0)
    assert r["dropped"] == [{"goal_id": "g-3-03", "holder": "zeta"}], "stdin never asks the walk"


def test_select_filters_from_the_walk_not_an_echo():
    skill = (SCRIPT.parent.parent.parent / ".claude" / "skills" / "aspirations-select" / "SKILL.md")
    text = skill.read_text(encoding="utf-8")
    assert "Bash: partner-held-goals.sh filter --from-walk" in text
    assert "echo '<ranked_goals as JSON>' | Bash: partner-held-goals.sh filter" not in text
