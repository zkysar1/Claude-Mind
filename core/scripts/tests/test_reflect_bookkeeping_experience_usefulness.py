"""reflect-bookkeeping experience-usefulness: Step 7.7f's experience bumps, spooled.

Step 7.7f used to bump each consulted experience record's
retrieval_stats.times_useful or times_noise with three calls per record: an
experience-read.sh, an inline python increment, and an experience-update-field.sh
that rewrote the whole store. The subcommand takes the whole cycle's list in one
call, appends each bump to the spool beside the OWNER's store
(_experience_stats_spool.record) and flushes each touched store once,
rate-limited. These tests pin the owner routing, the drain contracts it shares
with utilization-feedback's writer, and the skill text that calls it.
"""

import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _load():
    spec = importlib.util.spec_from_file_location(
        "rbk_usefulness_under_test", SCRIPTS / "reflect-bookkeeping.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def rbk():
    return _load()


@pytest.fixture
def own(rbk, monkeypatch, tmp_path):
    """The bound agent's dir is a tmp dir: no test touches a live spool."""
    d = tmp_path / "own"
    d.mkdir()
    monkeypatch.setattr(rbk, "AGENT_DIR", d)
    monkeypatch.setenv("MIND_AGENT", "own")
    return d


def _store(d, records):
    with open(d / "experience.jsonl", "w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r) + "\n")


def _read(d):
    with open(d / "experience.jsonl", encoding="utf-8") as f:
        return {r["id"]: r for r in map(json.loads, f) if r}


def _run(rbk, monkeypatch, capsys, payload):
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    monkeypatch.setattr(sys, "stdin", io.StringIO(raw))
    with pytest.raises(SystemExit) as ex:
        rbk.cmd_experience_usefulness(None)
    return ex.value.code, json.loads(capsys.readouterr().out)


def _rec(rid, rc=4, tu=1, tn=0):
    return {"id": rid, "retrieval_stats": {"retrieval_count": rc,
            "times_useful": tu, "times_noise": tn, "utility_ratio": 0.25}}


def test_bumps_land_in_the_own_store_with_the_ratio(rbk, own, monkeypatch, capsys):
    _store(own, [_rec("exp-a"), _rec("exp-b")])
    code, out = _run(rbk, monkeypatch, capsys,
                     [{"id": "exp-a", "useful": True},
                      {"id": "exp-b", "useful": False}])
    assert code == 0 and out["spooled"] == 2 and out["not_delivered"] == []
    assert [f["status"] for f in out["flushes"]] == ["flushed"]
    recs = _read(own)
    assert recs["exp-a"]["retrieval_stats"]["times_useful"] == 2
    assert recs["exp-a"]["retrieval_stats"]["utility_ratio"] == 0.5
    assert recs["exp-b"]["retrieval_stats"]["times_noise"] == 1


def test_records_route_to_their_owners_store(rbk, own, monkeypatch, capsys,
                                             tmp_path):
    other = tmp_path / "agents" / "bravo"
    other.mkdir(parents=True)
    _store(own, [_rec("exp-a")])
    _store(other, [_rec("exp-x")])
    import _paths
    monkeypatch.setattr(_paths, "agent_dir", lambda n: tmp_path / "agents" / n)
    code, out = _run(rbk, monkeypatch, capsys,
                     [{"id": "exp-x", "owner": "bravo", "useful": True},
                      {"id": "exp-a", "owner": "own", "useful": True}])
    assert code == 0 and len(out["flushes"]) == 2
    assert _read(other)["exp-x"]["retrieval_stats"]["times_useful"] == 2
    assert _read(own)["exp-a"]["retrieval_stats"]["times_useful"] == 2


def test_an_owner_that_is_not_an_agent_name_writes_nothing(rbk, own,
                                                           monkeypatch, capsys):
    _store(own, [_rec("exp-a")])
    code, out = _run(rbk, monkeypatch, capsys,
                     [{"id": "exp-a", "owner": "../own", "useful": True}])
    assert code == 1 and out["spooled"] == 0
    assert out["not_delivered"][0]["reason"] == "owner is not an agent name"
    assert _read(own)["exp-a"]["retrieval_stats"]["times_useful"] == 1


def test_a_record_without_retrieval_stats_is_not_given_one(rbk, own,
                                                          monkeypatch, capsys):
    _store(own, [{"id": "exp-bare"}])
    code, out = _run(rbk, monkeypatch, capsys, [{"id": "exp-bare", "useful": False}])
    assert code == 0
    assert "retrieval_stats" not in _read(own)["exp-bare"]


def test_items_without_a_boolean_useful_are_reported(rbk, own, monkeypatch, capsys):
    _store(own, [_rec("exp-a")])
    code, out = _run(rbk, monkeypatch, capsys,
                     {"records": [{"id": "exp-a", "useful": "yes"}, {"useful": True}]})
    assert code == 1 and out["spooled"] == 0 and len(out["not_delivered"]) == 2


def test_bad_input_exits_2(rbk, own, monkeypatch, capsys):
    assert _run(rbk, monkeypatch, capsys, "not json")[0] == 2
    assert _run(rbk, monkeypatch, capsys, "{\"records\": 3}")[0] == 2


def test_a_second_call_inside_the_interval_defers_the_write(rbk, own,
                                                            monkeypatch, capsys):
    _store(own, [_rec("exp-a")])
    _run(rbk, monkeypatch, capsys, [{"id": "exp-a", "useful": True}])
    code, out = _run(rbk, monkeypatch, capsys, [{"id": "exp-a", "useful": True}])
    assert code == 0 and out["flushes"][0]["status"] == "deferred"
    assert _read(own)["exp-a"]["retrieval_stats"]["times_useful"] == 2


def test_skill_step_7_7f_calls_the_subcommand_not_the_per_record_update():
    # Step 7.7f lives in the hypothesis-mode file since the reflect-on-outcome
    # split (PR 84).
    text = (REPO / "core/config/reflect-modes/outcome-hypothesis-2.md").read_text(
        encoding="utf-8")
    start = text.index("## Step 7.7f:")
    step = text[start:text.index("\n## Step 8:", start)]
    assert "reflect-bookkeeping.sh experience-usefulness" in step
    assert "experience-update-field.sh" not in step
    assert "experience-read.sh" not in step


# --- --retrieved (replay Step 4) ---------------------------------------------

class _Args:
    retrieved = True


def _run_retrieved(rbk, monkeypatch, capsys, payload):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    with pytest.raises(SystemExit) as ex:
        rbk.cmd_experience_usefulness(_Args())
    return ex.value.code, json.loads(capsys.readouterr().out)


def _spool_lines(own):
    import _experience_stats_spool as es
    path = es.spool_dir(own / "experience.jsonl") / es.SPOOL_NAME
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()]


def test_retrieved_bumps_retrieval_count_and_last_retrieved(rbk, own,
                                                            monkeypatch, capsys):
    from datetime import date
    _store(own, [_rec("exp-a"), _rec("exp-b")])
    code, out = _run_retrieved(rbk, monkeypatch, capsys,
                               [{"id": "exp-a", "useful": True},
                                {"id": "exp-b", "useful": False}])
    assert code == 0 and out["retrieved"] is True and out["not_bumped"] == []
    a = _read(own)["exp-a"]["retrieval_stats"]
    b = _read(own)["exp-b"]["retrieval_stats"]
    assert (a["retrieval_count"], a["times_useful"], a["utility_ratio"]) == (5, 2, 0.4)
    assert (b["retrieval_count"], b["times_noise"]) == (5, 1)
    assert a["last_retrieved"] == b["last_retrieved"] == date.today().isoformat()


def test_retrieved_lands_inside_the_interval(rbk, own, monkeypatch, capsys):
    # A rate-limited flush would defer the second call by up to an hour; the
    # archive sweep archives on retrieval_count == 0 meanwhile, so --retrieved
    # forces the flush and the counter is on the record when the call returns.
    _store(own, [_rec("exp-a", rc=0, tu=0)])
    _run_retrieved(rbk, monkeypatch, capsys, [{"id": "exp-a", "useful": False}])
    code, out = _run_retrieved(rbk, monkeypatch, capsys,
                               [{"id": "exp-a", "useful": False}])
    assert code == 0 and out["flushes"][0]["status"] == "flushed"
    assert _read(own)["exp-a"]["retrieval_stats"]["retrieval_count"] == 2
    assert _spool_lines(own) == []


def test_retrieved_gives_a_bare_record_a_block(rbk, own, monkeypatch, capsys):
    _store(own, [{"id": "exp-bare"}])
    code, out = _run_retrieved(rbk, monkeypatch, capsys,
                               [{"id": "exp-bare", "useful": False}])
    assert code == 0
    stats = _read(own)["exp-bare"]["retrieval_stats"]
    assert (stats["retrieval_count"], stats["times_noise"]) == (1, 1)


def test_retrieved_names_an_id_missing_from_the_store_at_call_time(
        rbk, own, monkeypatch, capsys):
    _store(own, [_rec("exp-a")])
    code, out = _run_retrieved(rbk, monkeypatch, capsys,
                               [{"id": "exp-a", "useful": True},
                                {"id": "exp-gone", "useful": True}])
    assert code == 1 and out["spooled"] == 2
    assert [n["id"] for n in out["not_bumped"]] == ["exp-gone"]
    assert "not in this agent's experience store" in out["not_bumped"][0]["reason"]
    assert _read(own)["exp-a"]["retrieval_stats"]["retrieval_count"] == 5


def test_retrieved_on_an_unreadable_store_is_never_a_clean_success(
        rbk, own, monkeypatch, capsys):
    # No experience.jsonl in the agent dir: the flush retains the batch, and
    # every spooled id is named as not landed instead of reading clean.
    code, out = _run_retrieved(rbk, monkeypatch, capsys,
                               [{"id": "exp-a", "useful": True}])
    assert code == 1 and out["flushes"][0]["status"] == "retained"
    assert [n["id"] for n in out["not_bumped"]] == ["exp-a"]
    assert out["not_bumped"][0]["reason"].startswith("flush retained")
    import _experience_stats_spool as es
    held = es.spool_dir(own / "experience.jsonl") / es.FLUSHING_NAME
    assert len(held.read_text(encoding="utf-8").splitlines()) == 2  # kept for later


def test_retrieved_names_lines_a_concurrent_flush_took(rbk, own, monkeypatch,
                                                       capsys):
    import _experience_stats_spool as es
    _store(own, [_rec("exp-a")])
    monkeypatch.setattr(es, "flush", lambda *a, **k: {
        "status": "flushed", "records": 0, "increments": 0, "missing": []})
    code, out = _run_retrieved(rbk, monkeypatch, capsys,
                               [{"id": "exp-a", "useful": True}])
    assert code == 1
    assert "concurrent flush" in out["not_bumped"][0]["reason"]
    monkeypatch.setattr(es, "flush", lambda *a, **k: {"status": "no_claim",
                                                      "dropped": 2})
    code, out = _run_retrieved(rbk, monkeypatch, capsys,
                               [{"id": "exp-a", "useful": True}])
    assert code == 1 and out["not_bumped"][0]["reason"].startswith("dropped")


def test_retrieved_never_bumps_another_agents_store(rbk, own, monkeypatch,
                                                    capsys, tmp_path):
    other = tmp_path / "agents" / "bravo"
    other.mkdir(parents=True)
    _store(own, [_rec("exp-a")])
    _store(other, [_rec("exp-x")])
    import _paths
    monkeypatch.setattr(_paths, "agent_dir", lambda n: tmp_path / "agents" / n)
    code, out = _run_retrieved(rbk, monkeypatch, capsys,
                               [{"id": "exp-x", "owner": "bravo", "useful": True},
                                {"id": "exp-a", "owner": "own", "useful": True}])
    assert code == 1 and out["spooled"] == 1
    assert out["not_delivered"][0]["id"] == "exp-x"
    assert _read(other)["exp-x"]["retrieval_stats"] == _rec("exp-x")["retrieval_stats"]
    assert _read(own)["exp-a"]["retrieval_stats"]["retrieval_count"] == 5


def test_without_retrieved_the_spool_lines_and_output_are_unchanged(
        rbk, own, monkeypatch, capsys):
    import _experience_stats_spool as es
    _store(own, [_rec("exp-a")])
    monkeypatch.setattr(es, "flush", lambda *a, **k: {"status": "deferred",
                                                      "pending_lines": 1})
    code, out = _run(rbk, monkeypatch, capsys, [{"id": "exp-a", "useful": False}])
    assert code == 0
    assert [(l["id"], l["counter"]) for l in _spool_lines(own)] == [("exp-a", "times_noise")]
    assert set(out) == {"subcommand", "spooled", "items", "not_delivered",
                        "flushes", "summary"}
    assert out["summary"] == "1 usefulness bump(s) spooled; 0 not delivered"


def test_replay_step_4_calls_the_subcommand_not_the_per_record_update():
    text = (REPO / ".claude/skills/replay/SKILL.md").read_text(encoding="utf-8")
    start = text.index("## Step 4: Reconsolidation Window")
    step = text[start:text.index("\n## Step 4.5:", start)]
    assert "reflect-bookkeeping.sh experience-usefulness --retrieved" in step
    assert "experience retrieval_stats" in step  # verification-checklist O8 item 40
    assert "experience-update-field.sh" not in step
    assert "experience-read.sh" not in step


def test_the_retrieved_flag_reaches_the_subcommand(rbk, own, monkeypatch, capsys):
    _store(own, [_rec("exp-a")])
    monkeypatch.setattr(rbk, "log_script_decision", lambda *a, **k: None)
    monkeypatch.setattr(sys, "argv", ["reflect-bookkeeping.py",
                                      "experience-usefulness", "--retrieved"])
    monkeypatch.setattr(sys, "stdin", io.StringIO('[{"id": "exp-a", "useful": true}]'))
    with pytest.raises(SystemExit) as ex:
        rbk.main()
    assert ex.value.code == 0 and json.loads(capsys.readouterr().out)["retrieved"]
    assert _read(own)["exp-a"]["retrieval_stats"]["retrieval_count"] == 5
