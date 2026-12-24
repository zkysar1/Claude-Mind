#!/usr/bin/env python3
"""Pins for the worker Phase 1 walk and the supply-gap park it feeds ().

THE DEFECT: worker-loop Phase 1 cut the ranking to 10 or 40 rows FIRST and only
then asked `worker_execute.py goal-eligible` once per candidate. On 2026-09-28
00:09Z a worker Body ran `goal-selector.sh select --top 40`, made 0 gate calls,
posted "SELECT returned no eligible goal ... all unclaimed candidates are
agent-queue-fenced ... or reducer-only", and parked. 33 of that top 40 passed
the gate, and other Bodies claimed its rank-1 and rank-2 goals within 30 min.

THE CONTRACT PINNED HERE:
  1. `worker_execute.py select-walk --top N` judges the WHOLE ranking in the
     scorer's order and drops reducer-only rows BEFORE the cut, so a run of them
     at the top cannot hide claimable work below (the order-of-operations fix).
     The walk lives on the worker side: goal-selector stays role-blind
     (test_selection_stays_role_blind pins that half).
  2. Each kept row carries its verdict word; nothing is re-sorted (guard-5135); a field
     that is not text is judged, never raised on (g-375-157).
  3. The agent-queue claim probe (a claim-table scan) runs once per walk.
  4. The census is written only into an existing session dir.
  5. A supply-gap park is refused, exit 5, until every census row is claimed or
     declined by id with a reason; the reducer-gone park is unchanged.
  6. The census names the scorer's top pick and whether the walk dropped it; the
     claim gate reads that pair (g-375-133).
  7. The HIGH-goal pace forecast (g-375-152): a yielded HIGH row is dropped before
     the cut and listed in the census; MEDIUM and LOW rows are never forecast; k
     counts yielded and MEDIUM rows but not reducer-only ones; select-walk measures
     the basis once, only when the walk meets a HIGH row, logs that walk once, and
     takes every row when the measurement fails. A park whose walk left HIGH rows
     to faster workers stamps supply_seen_at, and the park cap runs from it.
  8. A goal this session already holds in-progress outranks the walk (g-115-13227):
     select-walk prints only the held rows, runs no ranking and writes no census.
     With nothing held, or no answer from the store, the walk runs as before.
     8b. On a worker Body, a held goal whose own record reserves it for the reducer
     (claim-role-recheck's reducer-only verdict) is released by the walk itself, after
     a fresh read shows this session still holds it (guard-5423); any other held goal,
     or a failed read or release, stays held (2026-11-21).
     8c. With the held-progress trial on, a worker warns about a held goal whose record
     stood unchanged through held_progress.WARN_AFTER logged compactions, and releases
     it from HANDBACK_AFTER on once HANDBACK_MIN_HOURS have passed, after a fresh read
     shows this session still holds it unchanged; the box's walk then leaves it out for
     the cooldown. Trial off, a non-worker, or a failed read or release: it stays held.
  9. `claim-top` is Phase 1 + Phase 2 in one call (g-375-213): one walk, then the
     claim wrapper on the kept rows, the scorer's top first, each non-top row with
     the --deviation code its reason names (dropped -> self-abstention, yielded ->
     none, held elsewhere -> partner-claim, closed -> no-goals-rebound). Any other
     refusal stops it; a held claim, an empty walk and a failed walk each end on
     their own last line.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

import worker_execute as we  # noqa: E402

REAL_HELD_CLAIMS = we.held_claims
REAL_SMALL_WINDOW = we._small_window_session


@pytest.fixture(autouse=True)
def _large_window(monkeypatch, tmp_path):
    """Every walk here runs as a large-window session unless _store says otherwise, and the
    field writer is a path that does not exist, so no hand-back reaches the real store
    whatever window runs the suite."""
    monkeypatch.setattr(we, "_small_window_session", lambda: False)
    monkeypatch.setattr(we, "_ASPIRATIONS_UPDATE_GOAL", tmp_path / "no-update-goal.sh")


@pytest.fixture(autouse=True)
def _nothing_held(monkeypatch):
    """Every walk here runs as a session that holds nothing, so no test reaches the
    real store through the held-claim check. Section 8 patches it or calls
    REAL_HELD_CLAIMS."""
    monkeypatch.setattr(we, "held_claims", lambda sid: [])


@pytest.fixture(autouse=True)
def _tmp_agent_state(monkeypatch, tmp_path):
    """The agent state dir (the held-progress trial file and hand-back ledger) is a tmp
    dir in every test, never the box's own (guard-7706)."""
    monkeypatch.setattr(we, "agent_state_dir", lambda agent: tmp_path / "agents" / agent / "session")


def _load_body_manifest():
    spec = importlib.util.spec_from_file_location("body_manifest", CORE_SCRIPTS / "body-manifest.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bm = _load_body_manifest()
SID = "worker-sid-0053"
AGENT = "alpha"


def _row(i, **extra):
    """A row in the selector's brief shape (goal-selector.py _brief_rows)."""
    row = {"goal_id": f"g-900-{i:02d}", "source": "world", "title": f"T{i}", "score": 10.0 - i / 100,
           "skill": None, "executable_by_role": None, "recurring": False, "routed_to_me": False,
           "why": "priority +1"}
    row.update(extra)
    return row


def _now_naive_utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


# --- 1-3: the walk -------------------------------------------------------------

def test_reducer_only_rows_are_dropped_BEFORE_the_cut():
    """Twelve reducer-only rows at the top used to fill a --top 10 view entirely."""
    ranked = [_row(i, skill="/reflect") for i in range(12)] + [_row(i) for i in range(12, 27)]
    kept, census = we.worker_view(ranked, 10)
    assert [r["goal_id"] for r in kept] == [f"g-900-{i:02d}" for i in range(12, 22)]
    assert {r["verdict"] for r in kept} == {"undetermined"}
    assert census["reducer_only_skipped"] == 12 and census["walked"] == 22
    assert census["ranked_total"] == 27 and census["undetermined"] == 10


def test_the_scorer_order_is_kept_and_every_row_names_its_verdict():
    ranked = [_row(0, skill="/tree"), _row(1, skill="/reflect"), _row(2),
              _row(3, executable_by_role="worker"), _row(4, executable_by_role="reducer"),
              _row(5)]
    kept, census = we.worker_view(ranked, 10)
    assert [(r["goal_id"], r["verdict"]) for r in kept] == [
        ("g-900-00", "eligible"), ("g-900-02", "undetermined"),
        ("g-900-03", "eligible"), ("g-900-05", "undetermined")]
    assert census["eligible"] == 2 and census["undetermined"] == 2
    assert census["reducer_only_skipped"] == 2 and census["walked"] == 6
    assert census["rows"] == [{"goal_id": r["goal_id"], "verdict": r["verdict"]} for r in kept]
    assert "verdict" not in ranked[0], "the selector's rows are not mutated"


def test_a_row_released_on_role_grounds_is_dropped_before_the_cut():
    """: three Bodies released a Studio-only goal and the walk offered it a fourth."""
    at = "2026-11-06T19:45:01"
    ranked = [_row(0, role_release_at=at), _row(1), _row(2, role_release_at=at), _row(3), _row(4)]
    kept, census = we.worker_view(ranked, 2)
    assert [r["goal_id"] for r in kept] == ["g-900-01", "g-900-03"]
    assert census["role_released_skipped"] == ["g-900-00", "g-900-02"]
    assert census["scorer_top"] == "g-900-00" and census["scorer_top_dropped"] is True


def test_a_stamped_worker_row_stays_though_a_body_released_it():
    """The stamp is its author's declaration; a release is one Body's judgement."""
    ranked = [_row(0, executable_by_role="worker", role_release_at="2026-11-06T19:45:01"), _row(1)]
    kept, census = we.worker_view(ranked, 10)
    assert [r["goal_id"] for r in kept] == ["g-900-00", "g-900-01"]
    assert census["role_released_skipped"] == [] and census["scorer_top_dropped"] is False


def test_a_row_this_box_released_for_locus_is_dropped_before_the_cut():
    """: a Body released a goal for locus and its next walk offered it first."""
    ranked = [_row(0, locus_release_boxes=["box-a"]), _row(1),
              _row(2, locus_release_boxes=["box-c", "box-a"]), _row(3), _row(4)]
    kept, census = we.worker_view(ranked, 2, box="box-a")
    assert [r["goal_id"] for r in kept] == ["g-900-01", "g-900-03"]
    assert census["locus_released_skipped"] == ["g-900-00", "g-900-02"]
    assert census["scorer_top"] == "g-900-00" and census["scorer_top_dropped"] is True


def test_a_locus_release_from_another_box_keeps_the_row():
    """Per box: another box may hold the tool this one lacks."""
    ranked = [_row(0, locus_release_boxes=["box-b"]), _row(1)]
    kept, census = we.worker_view(ranked, 10, box="box-a")
    assert [r["goal_id"] for r in kept] == ["g-900-00", "g-900-01"]
    assert census["locus_released_skipped"] == [] and census["scorer_top_dropped"] is False


def test_a_worker_stamp_does_not_keep_a_row_this_box_released_for_locus():
    """The stamp says a worker may run the goal, not that this box can."""
    ranked = [_row(0, executable_by_role="worker", locus_release_boxes=["box-a"]), _row(1)]
    kept, census = we.worker_view(ranked, 10, box="box-a")
    assert [r["goal_id"] for r in kept] == ["g-900-01"]
    assert census["locus_released_skipped"] == ["g-900-00"]


@pytest.mark.parametrize("box", ["", "unknown", "UNKNOWN", "   "])
def test_a_box_with_no_usable_name_drops_nothing(box):
    """Fails open: the release writer records 'unknown' when gethostname fails."""
    ranked = [_row(0, locus_release_boxes=["unknown", ""]), _row(1)]
    kept, census = we.worker_view(ranked, 10, box=box)
    assert len(kept) == 2 and census["locus_released_skipped"] == []


def test_the_default_box_is_this_hosts_name(monkeypatch):
    monkeypatch.setattr(we.socket, "gethostname", lambda: "box-a")
    _, census = we.worker_view([_row(0, locus_release_boxes=["box-a"]), _row(1)], 10)
    assert census["locus_released_skipped"] == ["g-900-00"]
    monkeypatch.setattr(we.socket, "gethostname", lambda: "box-d")
    _, census = we.worker_view([_row(0, locus_release_boxes=["box-a"]), _row(1)], 10)
    assert census["locus_released_skipped"] == []


def test_the_census_names_the_scorer_top_and_whether_the_walk_dropped_it():
    """Row 0 is the goal the selector's scorer-verdict sidecar records as its top
    pick. Only a drop of THAT row counts; a dropped row below it does not."""
    _, census = we.worker_view([_row(0, skill="/reflect"), _row(1), _row(2)], 10)
    assert (census["scorer_top"], census["scorer_top_dropped"]) == ("g-900-00", True)
    _, census = we.worker_view([_row(0), _row(1, skill="/reflect"), _row(2)], 10)
    assert (census["scorer_top"], census["scorer_top_dropped"]) == ("g-900-00", False)
    _, census = we.worker_view([], 10)
    assert (census["scorer_top"], census["scorer_top_dropped"]) == (None, False)


def test_a_field_that_is_not_text_is_judged_never_raised():
    """goal_eligibility promises a fallback for an unrecognised value, but a role or source that
    is not text (a stray True, a list, a number) raised in .strip() and took the walk down. It is
    read as text now, inside goal_eligibility, so every caller has it and a bad role still names
    itself (g-375-157). A skill never raised: normalize_skill reads it through str(). The marked
    row is the control."""
    ranked = [_row(0, executable_by_role=True), _row(1, executable_by_role=["worker"]),
              _row(2, skill=["/reflect"]), _row(3, source=7), _row(4, executable_by_role="worker")]
    kept, _census = we.worker_view(ranked, 10)
    assert [(r["goal_id"], r["verdict"]) for r in kept] == [
        ("g-900-00", "undetermined"), ("g-900-01", "undetermined"), ("g-900-02", "undetermined"),
        ("g-900-03", "undetermined"), ("g-900-04", "eligible")]
    for bad in (True, ["worker"], 7):
        assert "UNRECOGNISED" in we.goal_eligibility(None, bad).reason, bad


def test_the_agent_queue_claim_probe_runs_once_per_walk(monkeypatch):
    calls = []

    def probe(agent):
        calls.append(agent)
        return (False, "live-claims")

    monkeypatch.setattr(we, "_agent_queue_claim_probe", probe)
    ranked = [_row(i, source="agent") for i in range(5)] + [_row(i) for i in range(5, 8)]
    kept, census = we.worker_view(ranked, 10, agent=AGENT)
    assert len(calls) == 1, "one claim-table scan per walk, not one per agent-queue row"
    assert census["reducer_only_skipped"] == 5
    assert [r["goal_id"] for r in kept] == ["g-900-05", "g-900-06", "g-900-07"]


# --- the one-call CLI and the selector it runs ------------------------------------

def test_select_walk_prints_the_kept_rows_the_census_and_the_selector_banners(
        tmp_path, monkeypatch, capsys):
    ranked = [_row(0, executable_by_role="reducer")] + [_row(i) for i in range(1, 4)]
    selector_err = ("[goal-selector] strategic focus: a banner the Body must still see\n"
                    "[goal-selector] --top 1000000: showing 4 of 4 ranked candidates\n")
    monkeypatch.setattr(we, "_ranked_rows", lambda: (ranked, selector_err))
    sess = tmp_path / "sessions" / SID
    sess.mkdir(parents=True)
    monkeypatch.setattr(we, "agent_session_dir", lambda agent, sid: tmp_path / "sessions" / sid)
    monkeypatch.setenv("MIND_SID", SID)
    monkeypatch.setenv("MIND_AGENT", AGENT)
    assert we._main(["select-walk", "--top", "10"]) == 0
    cap = capsys.readouterr()
    rows = json.loads(cap.out)
    assert [(r["goal_id"], r["verdict"]) for r in rows] == [
        ("g-900-01", "undetermined"), ("g-900-02", "undetermined"), ("g-900-03", "undetermined")]
    assert "a banner the Body must still see" in cap.err
    assert "--top 1000000" not in cap.err, "the selector's slice line names a top never asked for"
    assert "[select-walk] showing 3 of 4" in cap.err
    assert "1 reducer-only row(s) among the first 4 dropped BEFORE the cut" in cap.err
    doc = json.loads((sess / we.SELECT_CENSUS_FILENAME).read_text(encoding="utf-8"))
    assert doc["sid"] == SID and [r["goal_id"] for r in doc["rows"]] == ["g-900-01", "g-900-02", "g-900-03"]
    assert (doc["scorer_top"], doc["scorer_top_dropped"]) == ("g-900-00", True), \
        "the file the claim gate reads carries the pair"


def test_select_walk_refuses_top_zero_and_reports_a_failed_selector(monkeypatch, capsys):
    assert we._main(["select-walk", "--top", "0"]) == 2

    def boom():
        raise RuntimeError("goal-selector.sh select exited 1: store unreachable")

    monkeypatch.setattr(we, "_ranked_rows", boom)
    assert we._main(["select-walk", "--top", "10"]) == 3
    cap = capsys.readouterr()
    assert cap.out == "", "a failed selector must never print an empty list"
    assert "store unreachable" in cap.err


def _fake_selector(tmp_path, body):
    script = tmp_path / "fake-selector.sh"
    script.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    script.chmod(0o755)
    return script


def test_ranked_rows_runs_the_selector_with_a_whole_ranking_slice(tmp_path, monkeypatch):
    """The real subprocess path, against a stand-in selector that echoes its args."""
    script = _fake_selector(tmp_path, (
        "echo \"[{\\\"goal_id\\\": \\\"g-900-01\\\", \\\"args\\\": \\\"$*\\\"}]\"\n"
        "echo '[goal-selector] a banner' >&2\n"))
    monkeypatch.setattr(we, "_SELECTOR", script)
    rows, err = we._ranked_rows()
    assert rows == [{"goal_id": "g-900-01", "args": f"select --top {we._SELECT_EVERY_ROW}"}]
    assert "a banner" in err


@pytest.mark.parametrize("body, words", [
    ("echo 'store unreachable' >&2; exit 4\n", "exited 4"),
    ("echo 'not json'\n", "printed no JSON"),
    ("echo '{\"goal_id\": \"g-900-01\"}'\n", "printed a dict"),
])
def test_ranked_rows_raises_rather_than_returning_an_empty_ranking(tmp_path, monkeypatch, body, words):
    monkeypatch.setattr(we, "_SELECTOR", _fake_selector(tmp_path, body))
    with pytest.raises(RuntimeError, match=words):
        we._ranked_rows()


def test_ranked_rows_carries_the_selectors_exit_code(tmp_path, monkeypatch):
    monkeypatch.setattr(we, "_SELECTOR", _fake_selector(
        tmp_path, "echo 'meta tier NOT READY' >&2; exit 10\n"))
    with pytest.raises(we.SelectorFailed) as caught:
        we._ranked_rows()
    assert caught.value.returncode == we.SELECTOR_META_NOT_READY


def test_the_meta_exit_code_is_the_selectors_own():
    src = (Path(we.__file__).resolve().parent / "goal-selector.py").read_text(encoding="utf-8")
    assert f"\nEXIT_META_NOT_READY = {we.SELECTOR_META_NOT_READY}\n" in src


def _fake_init(tmp_path, monkeypatch, rc=0):
    """A stand-in init-mind.sh that records the argument it was given."""
    marker = tmp_path / "init-ran-with"
    script = tmp_path / "fake-init-mind.sh"
    script.write_text("#!/usr/bin/env bash\n"
                      f"printf '%s' \"$1\" > '{marker.as_posix()}'\n"
                      "echo 'init said: tier still missing' >&2\n"
                      f"exit {rc}\n", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setattr(we, "_INIT_MIND", script)
    return marker


def _selector_answers(monkeypatch, *answers):
    """_ranked_rows raises or returns each answer in turn; returns the calls made."""
    calls = []

    def ranked():
        answer = answers[len(calls)]
        calls.append(answer)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(we, "_ranked_rows", ranked)
    return calls


def _meta_not_ready():
    return we.SelectorFailed(we.SELECTOR_META_NOT_READY,
                             "goal-selector.sh select exited 10: meta tier NOT READY")


def test_an_unready_meta_tier_is_initialized_once_and_ranked_again(tmp_path, monkeypatch, capsys):
    """: on 2026-10-29 a worker on a fresh box hit selector exit 10 and
    parked until a person ran the init. The user granted a worker that init
    (2026-10-30): select-walk runs it once, with the agent as its argument, then
    walks the second ranking as usual."""
    marker = _fake_init(tmp_path, monkeypatch)
    calls = _selector_answers(monkeypatch, _meta_not_ready(), ([_row(1)], ""))
    (tmp_path / "sessions" / SID).mkdir(parents=True)
    monkeypatch.setattr(we, "agent_session_dir", lambda agent, sid: tmp_path / "sessions" / sid)
    monkeypatch.setenv("MIND_SID", SID)
    monkeypatch.setenv("MIND_AGENT", "agent-x")
    assert we._main(["select-walk", "--top", "10"]) == 0
    cap = capsys.readouterr()
    assert [r["goal_id"] for r in json.loads(cap.out)] == ["g-900-01"]
    assert marker.read_text(encoding="utf-8") == "agent-x"
    assert len(calls) == 2
    assert "running init-mind.sh agent-x once" in cap.err
    assert "NOT AN EMPTY QUEUE" not in cap.err


@pytest.mark.parametrize("init_rc, still_unready, words", [
    (3, False, "init-mind.sh exited 3: init said: tier still missing"),
    (0, True, "init-mind.sh ran clean, but the selector still failed"),
])
def test_an_init_that_does_not_heal_the_tier_parks_and_says_so(
        tmp_path, monkeypatch, capsys, init_rc, still_unready, words):
    _fake_init(tmp_path, monkeypatch, rc=init_rc)
    answers = [_meta_not_ready()] + ([_meta_not_ready()] if still_unready else [])
    calls = _selector_answers(monkeypatch, *answers)
    monkeypatch.setenv("MIND_AGENT", "agent-x")
    assert we._main(["select-walk", "--top", "10"]) == 3
    cap = capsys.readouterr()
    assert cap.out == "", "a walk that ranked nothing prints no list"
    assert len(calls) == len(answers), "the init runs once, never in a loop"
    assert "NOT AN EMPTY QUEUE" in cap.err and words in cap.err
    assert "`! bash core/scripts/init-mind.sh agent-x`" in cap.err


def test_any_other_selector_fault_runs_no_init(tmp_path, monkeypatch, capsys):
    marker = _fake_init(tmp_path, monkeypatch)
    _selector_answers(monkeypatch, we.SelectorFailed(4, "goal-selector.sh select exited 4: ..."))
    monkeypatch.setenv("MIND_AGENT", "agent-x")
    assert we._main(["select-walk", "--top", "10"]) == 3
    assert not marker.exists()
    assert "NOT AN EMPTY QUEUE" not in capsys.readouterr().err


# --- 4: the census write --------------------------------------------------------

def test_the_census_is_written_only_into_an_existing_session_dir(tmp_path):
    census = {"top": 40, "rows": [{"goal_id": "g-900-01", "verdict": "undetermined"}]}
    missing = tmp_path / "sessions" / "nope"
    we.write_select_census(census, missing)
    assert not missing.exists(), "a census write must never create a session dir"
    sess = tmp_path / "sessions" / "sid-1"
    sess.mkdir(parents=True)
    we.write_select_census(census, sess)
    doc = json.loads((sess / we.SELECT_CENSUS_FILENAME).read_text(encoding="utf-8"))
    assert doc["rows"] == census["rows"] and doc["top"] == 40 and doc["sid"] == "sid-1"
    age = (_now_naive_utc() - datetime.fromisoformat(doc["ts"])).total_seconds()
    assert 0 <= age < 120, "ts is naive UTC, the form supply_gap_refusals parses"
    assert list(sess.glob(".select-census.*")) == [], "no temp file left behind"


# --- 5: the refusal rules -------------------------------------------------------

def _census(top=40, rows=(), age_s=60, ts=None):
    ts = ts or (_now_naive_utc() - timedelta(seconds=age_s)).strftime("%Y-%m-%dT%H:%M:%S")
    return {"ts": ts, "top": top, "walked": top, "eligible": 0, "undetermined": len(rows),
            "reducer_only_skipped": 0,
            "rows": [{"goal_id": g, "verdict": "undetermined"} for g in rows]}


def test_no_census_means_the_gate_was_never_asked():
    (reason,) = we.supply_gap_refusals(None, {})
    assert "no SELECT census" in reason


@pytest.mark.parametrize("shape, words", [
    (dict(age_s=we.CENSUS_MAX_AGE_S + 120), "min old"),
    (dict(ts="yesterday"), "no readable ts"),
    (dict(top=10, rows=[f"g-900-{i:02d}" for i in range(10)]), "walk stopped at --top 10"),
])
def test_a_stale_unreadable_or_shallow_census_is_refused(shape, words):
    # Built here, not in the list: _census reads the clock and the list runs at collection, so a
    # census made there is 30+ min old when a long single-process run reaches this test ().
    (reason,) = we.supply_gap_refusals(_census(**shape), {})
    assert words in reason


def test_each_undeclined_row_is_named_and_declined_rows_are_not():
    census = _census(rows=["g-900-01", "g-900-02", "g-900-03"])
    refusals = we.supply_gap_refusals(census, {"g-900-02": "needs the Studio box"})
    assert len(refusals) == 2
    assert refusals[0].startswith("g-900-01 is undetermined") and "--decline g-900-01=" in refusals[0]
    assert refusals[1].startswith("g-900-03 is undetermined")


def test_a_fully_answered_or_empty_census_allows_the_park():
    census = _census(rows=["g-900-01", "g-900-02"])
    assert we.supply_gap_refusals(census, {"g-900-01": "a", "g-900-02": "b"}) == []
    assert we.supply_gap_refusals(_census(rows=[]), {}) == [], "an empty walk is a real gap"
    short = _census(top=10, rows=["g-900-01"])
    assert we.supply_gap_refusals(short, {"g-900-01": "c"}) == [], \
        "a --top 10 view that came back short walked the whole ranking"


# --- 5 (CLI): park --supply-gap -------------------------------------------------

def _worker_body(tmp_path, monkeypatch):
    adir = tmp_path / "agents" / AGENT
    (adir / "session").mkdir(parents=True)
    (adir / "session" / "running-session-id").write_text("reducer-sid-9\n", encoding="utf-8")
    (adir / "session" / "working-memory.yaml").write_bytes(b"slot: x\n")
    bm.write_manifest(SID, AGENT, project_root=tmp_path, role="worker")
    monkeypatch.setattr(bm, "_project_root", lambda: tmp_path)
    return adir / "sessions" / SID


def _state(tmp_path):
    return bm.read_manifest(SID, AGENT, project_root=tmp_path)["body_state"]


def _park(capsys, *extra):
    rc = bm.main(["park", "--sid", SID, "--agent", AGENT, *extra])
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


def test_a_supply_park_with_no_census_is_refused_and_parks_nothing(tmp_path, monkeypatch, capsys):
    _worker_body(tmp_path, monkeypatch)
    rc, out, err = _park(capsys, "--supply-gap")
    assert (rc, out.strip()) == (5, "refused") and "no SELECT census" in err
    assert _state(tmp_path) == "active"


def test_a_supply_park_names_the_rows_left_open(tmp_path, monkeypatch, capsys):
    sess = _worker_body(tmp_path, monkeypatch)
    (sess / we.SELECT_CENSUS_FILENAME).write_text(
        json.dumps(_census(rows=["g-900-01", "g-900-02"])), encoding="utf-8")
    rc, out, err = _park(capsys, "--supply-gap", "--decline", "g-900-01=needs the Studio box")
    assert rc == 5 and "g-900-02 is undetermined" in err and "g-900-01" not in err
    assert _state(tmp_path) == "active"


def test_a_supply_park_with_every_row_declined_parks_and_prints_the_census(
        tmp_path, monkeypatch, capsys):
    sess = _worker_body(tmp_path, monkeypatch)
    (sess / we.SELECT_CENSUS_FILENAME).write_text(
        json.dumps(_census(rows=["g-900-01", "g-900-02"])), encoding="utf-8")
    rc, out, _ = _park(capsys, "--supply-gap", "--decline", "g-900-01=a",
                       "--decline", "g-900-02=b")
    lines = out.strip().splitlines()
    assert rc == 0 and lines[0] == "parked"
    assert lines[1].startswith("select census --top 40:") and lines[1].endswith("declined 2")
    assert _state(tmp_path) == "parked"


@pytest.mark.parametrize("args", [["--decline", "g-900-01=a"], ["--supply-gap", "--decline", "g-900-01"],
                                  ["--supply-gap", "--decline", "g-900-01=  "]])
def test_a_misused_decline_is_a_usage_error(tmp_path, monkeypatch, capsys, args):
    _worker_body(tmp_path, monkeypatch)
    rc, _, err = _park(capsys, *args)
    assert rc == 2 and "--decline" in err
    assert _state(tmp_path) == "active"


def test_the_reducer_gone_park_is_unchanged(tmp_path, monkeypatch, capsys):
    """Positive control: no flag, no census, and the Phase 0.5 park still parks."""
    _worker_body(tmp_path, monkeypatch)
    rc, out, _ = _park(capsys)
    assert (rc, out.strip()) == (0, "parked") and _state(tmp_path) == "parked"


# --- 7: the HIGH-goal pace forecast () ------------------------------------

def _pace(yield_through=0, calls=None):
    """A pace(k) that yields every HIGH row at a place <= yield_through."""
    def pace(k):
        if calls is not None:
            calls.append(k)
        if k <= yield_through:
            return {"decision": "yield", "k": k, "fast_finish_hours": float(k), "own_finish_hours": 20.0}
        return {"decision": "take", "k": k, "fast_finish_hours": 99.0, "own_finish_hours": 20.0}
    return pace


def test_a_yielded_high_row_is_dropped_before_the_cut_and_listed():
    ranked = [_row(0, priority="HIGH"), _row(1, priority="HIGH"), _row(2, priority="MEDIUM"),
              _row(3, priority="HIGH")]
    kept, census = we.worker_view(ranked, 2, pace=_pace(yield_through=2))
    assert [r["goal_id"] for r in kept] == ["g-900-02", "g-900-03"]
    assert census["pace_yielded"] == 2 and census["scorer_top_yielded"] is True
    assert census["forecasts"] == [
        {"goal_id": "g-900-00", "k": 1, "decision": "yield", "fast_finish_hours": 1.0},
        {"goal_id": "g-900-01", "k": 2, "decision": "yield", "fast_finish_hours": 2.0},
        {"goal_id": "g-900-03", "k": 4, "decision": "take", "fast_finish_hours": 99.0}]
    assert census["rows"] == [{"goal_id": "g-900-02", "verdict": "undetermined"},
                              {"goal_id": "g-900-03", "verdict": "undetermined"}]


def test_medium_and_low_rows_are_never_forecast():
    calls = []
    ranked = [_row(0, priority="MEDIUM"), _row(1, priority="LOW"), _row(2), _row(3, priority="HIGH")]
    kept, census = we.worker_view(ranked, 10, pace=_pace(yield_through=100, calls=calls))
    assert calls == [4], "only the HIGH row is forecast, at its place among takeable rows"
    assert [r["goal_id"] for r in kept] == ["g-900-00", "g-900-01", "g-900-02"]
    assert census["pace_yielded"] == 1 and census["scorer_top_yielded"] is False


def test_k_counts_yielded_and_medium_rows_but_never_reducer_only_ones():
    calls = []
    ranked = [_row(0, skill="/reflect", priority="HIGH"),       # reducer-only: not a place
              _row(1, priority="HIGH"), _row(2, priority="MEDIUM"),
              _row(3, executable_by_role="reducer", priority="HIGH"),
              _row(4, priority="HIGH")]
    kept, census = we.worker_view(ranked, 10, pace=_pace(yield_through=1, calls=calls))
    assert calls == [1, 3]
    assert [r["goal_id"] for r in kept] == ["g-900-02", "g-900-04"]
    assert census["reducer_only_skipped"] == 2 and census["scorer_top_dropped"] is True
    assert census["scorer_top_yielded"] is False, "the top was dropped as reducer-only, not yielded"


def test_without_a_pace_the_walk_is_unchanged():
    kept, census = we.worker_view([_row(0, priority="HIGH"), _row(1, priority="HIGH")], 10)
    assert [r["goal_id"] for r in kept] == ["g-900-00", "g-900-01"]
    assert (census["pace_yielded"], census["forecasts"], census["scorer_top_yielded"]) == (0, [], False)


ARMED = {"own_harness": "zakcode", "own_pace_hours": 20.0, "window_hours": 20.0,
         "rate_per_hour": 1.0, "fast_pace_hours": 1.0, "armed": True,
         "faster": {"claude-code": {"live": 2, "pace_hours": 1.0, "closed_in_window": 20}},
         "reason": "faster workers closed 20 goal(s) in the last 20 h, 2 live now"}


def _select_walk(tmp_path, monkeypatch, capsys, ranked, basis=None, error=None):
    """Run select-walk with a stand-in measurement and log; return (stdout rows,
    stderr, census file, measurement calls, logged walks)."""
    import pace_forecast
    measured, logged = [], []

    def measure(agent, sid, now=None):
        measured.append((agent, sid))
        if error is not None:
            raise error
        return dict(basis)

    monkeypatch.setattr(pace_forecast, "measure_basis", measure)
    monkeypatch.setattr(pace_forecast, "log_walk",
                        lambda b, f, *, caller: logged.append((b, f, caller)))
    monkeypatch.setattr(we, "_ranked_rows", lambda: (ranked, ""))
    sess = tmp_path / "sessions" / SID
    sess.mkdir(parents=True)
    monkeypatch.setattr(we, "agent_session_dir", lambda agent, sid: tmp_path / "sessions" / sid)
    monkeypatch.setenv("MIND_SID", SID)
    monkeypatch.setenv("MIND_AGENT", AGENT)
    assert we._main(["select-walk", "--top", "10"]) == 0
    cap = capsys.readouterr()
    doc = json.loads((sess / we.SELECT_CENSUS_FILENAME).read_text(encoding="utf-8"))
    return json.loads(cap.out), cap.err, doc, measured, logged


def test_select_walk_measures_once_logs_once_and_hides_the_yielded_rows(tmp_path, monkeypatch, capsys):
    ranked = [_row(0, priority="HIGH"), _row(1, priority="MEDIUM"), _row(2, priority="HIGH")]
    rows, err, doc, measured, logged = _select_walk(tmp_path, monkeypatch, capsys, ranked, basis=ARMED)
    assert [r["goal_id"] for r in rows] == ["g-900-01"]
    assert measured == [(AGENT, SID)], "one measurement per walk, however many HIGH rows"
    assert "HIGH-goal pace forecast: faster workers closed 20 goal(s)" in err
    assert "2 HIGH row(s) left to faster sessions" in err
    assert doc["pace"] == ARMED and doc["pace_yielded"] == 2
    assert [(f["goal_id"], f["k"], f["decision"]) for f in doc["forecasts"]] == [
        ("g-900-00", 1, "yield"), ("g-900-02", 3, "yield")]
    assert len(logged) == 1 and logged[0] == (ARMED, doc["forecasts"], "worker_execute.py select-walk")


def test_a_forecast_module_that_will_not_import_shows_every_row(tmp_path, monkeypatch, capsys):
    """The forecast both walks share lives in pace_forecast (). If it cannot even be
    imported, the walk still stands and shows every row, as before the forecast existed."""
    import builtins
    real_import = builtins.__import__

    def no_pace(name, *args, **kwargs):
        if name == "pace_forecast":
            raise ImportError("pace_forecast unavailable")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(we, "_ranked_rows", lambda: ([_row(0, priority="HIGH"), _row(1)], ""))
    (tmp_path / "sessions" / SID).mkdir(parents=True)
    monkeypatch.setattr(we, "agent_session_dir", lambda agent, sid: tmp_path / "sessions" / sid)
    monkeypatch.setenv("MIND_SID", SID)
    monkeypatch.setenv("MIND_AGENT", AGENT)
    monkeypatch.setattr(builtins, "__import__", no_pace)
    assert we._main(["select-walk", "--top", "10"]) == 0
    cap = capsys.readouterr()
    assert [r["goal_id"] for r in json.loads(cap.out)] == ["g-900-00", "g-900-01"]
    assert "HIGH-goal pace forecast unavailable (ImportError: pace_forecast unavailable)" in cap.err


def test_a_walk_with_no_high_row_measures_and_logs_nothing(tmp_path, monkeypatch, capsys):
    ranked = [_row(0, priority="MEDIUM"), _row(1)]
    rows, err, doc, measured, logged = _select_walk(tmp_path, monkeypatch, capsys, ranked, basis=ARMED)
    assert [r["goal_id"] for r in rows] == ["g-900-00", "g-900-01"]
    assert (measured, logged) == ([], [])
    assert "pace" not in doc and "pace forecast" not in err


def test_a_failed_measurement_takes_every_row_and_says_so(tmp_path, monkeypatch, capsys):
    ranked = [_row(0, priority="HIGH"), _row(1, priority="HIGH")]
    rows, err, doc, measured, logged = _select_walk(
        tmp_path, monkeypatch, capsys, ranked, error=OSError("store unreachable"))
    assert [r["goal_id"] for r in rows] == ["g-900-00", "g-900-01"]
    assert len(measured) == 1, "a failed measurement is not retried within the walk"
    assert "forecast unavailable (OSError: store unreachable)" in err
    assert doc["pace"]["error"] == "OSError: store unreachable" and doc["pace_yielded"] == 0
    assert len(logged) == 1, "the failure is logged like any other walk"


def test_a_forecast_that_raises_takes_the_row_and_the_walk_stands(tmp_path, monkeypatch, capsys):
    import pace_forecast

    def boom(k, walk_basis):
        raise ZeroDivisionError("division by zero")

    monkeypatch.setattr(pace_forecast, "forecast", boom)
    ranked = [_row(0, priority="HIGH"), _row(1, priority="HIGH")]
    rows, err, doc, measured, logged = _select_walk(tmp_path, monkeypatch, capsys, ranked, basis=ARMED)
    assert [r["goal_id"] for r in rows] == ["g-900-00", "g-900-01"]
    assert "forecast unavailable (ZeroDivisionError: division by zero)" in err, \
        "positive control: the forecast ran and raised"
    assert doc["pace"]["error"] == "ZeroDivisionError: division by zero"
    assert doc["pace"]["rate_per_hour"] == ARMED["rate_per_hour"], "what was measured is kept"
    assert doc["pace_yielded"] == 0 and len(measured) == 1 and len(logged) == 1


def _set_manifest(tmp_path, **fields):
    data = bm.read_manifest(SID, AGENT, project_root=tmp_path)
    data.update(fields)
    path = tmp_path / "agents" / AGENT / "sessions" / SID / bm._MANIFEST_FILENAME
    path.write_text(bm._render_manifest(data), encoding="utf-8")


def _ago(hours):
    """A manifest stamp `hours` ago, on body-manifest's own clock (naive local)."""
    return (datetime.now() - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S")


def test_a_park_that_left_high_rows_to_faster_workers_stamps_supply_seen(tmp_path, monkeypatch, capsys):
    sess = _worker_body(tmp_path, monkeypatch)
    (sess / we.SELECT_CENSUS_FILENAME).write_text(
        json.dumps(dict(_census(rows=["g-900-01"]), pace_yielded=3)), encoding="utf-8")
    rc, out, _ = _park(capsys, "--supply-gap", "--decline", "g-900-01=a")
    lines = out.strip().splitlines()
    assert rc == 0 and lines[0] == "parked"
    assert lines[1].endswith("declined 1; 3 HIGH row(s) left to faster workers")
    m = bm.read_manifest(SID, AGENT, project_root=tmp_path)
    assert m["supply_seen_at"] == m["parked_at"]


def test_a_park_with_no_yield_stamps_nothing(tmp_path, monkeypatch, capsys):
    sess = _worker_body(tmp_path, monkeypatch)
    (sess / we.SELECT_CENSUS_FILENAME).write_text(json.dumps(_census(rows=[])), encoding="utf-8")
    rc, out, _ = _park(capsys, "--supply-gap")
    assert rc == 0 and "faster workers" not in out
    assert "supply_seen_at" not in bm.read_manifest(SID, AGENT, project_root=tmp_path)


def test_a_re_park_that_saw_supply_restarts_the_cap_clock_and_resume_clears_it(tmp_path, monkeypatch):
    _worker_body(tmp_path, monkeypatch)
    assert bm.park_body(SID, AGENT, project_root=tmp_path) == "parked"
    _set_manifest(tmp_path, parked_at=_ago(bm.PARK_MAX_HOURS + 10), last_parked_at=_ago(2))
    assert bm.park_expired(SID, AGENT, project_root=tmp_path) is True, "positive control"
    assert bm.park_body(SID, AGENT, project_root=tmp_path, supply_seen=True) == "already-parked"
    m = bm.read_manifest(SID, AGENT, project_root=tmp_path)
    assert m["supply_seen_at"] == m["last_parked_at"] != m["parked_at"]
    assert bm.park_expired(SID, AGENT, project_root=tmp_path) is False
    bm.resume_body(SID, AGENT, project_root=tmp_path)
    assert "supply_seen_at" not in bm.read_manifest(SID, AGENT, project_root=tmp_path)


@pytest.mark.parametrize("seen, expired", [
    (None, True),                                   # no supply seen: the original clock
    (1, False),                                     # supply seen an hour ago
    (bm.PARK_MAX_HOURS + 20, True),                 # an OLDER stamp never extends the park
    ("not-a-time", False),                          # unreadable: stay parked (fail-safe)
])
def test_the_park_cap_runs_from_the_later_stamp(tmp_path, monkeypatch, seen, expired):
    _worker_body(tmp_path, monkeypatch)
    bm.park_body(SID, AGENT, project_root=tmp_path)
    stamp = _ago(seen) if isinstance(seen, (int, float)) else seen
    _set_manifest(tmp_path, parked_at=_ago(bm.PARK_MAX_HOURS + 10), supply_seen_at=stamp)
    assert bm.park_expired(SID, AGENT, project_root=tmp_path) is expired


# --- 8: a claim this session already holds () ------------------------

def _held_walk(tmp_path, monkeypatch, capsys, held):
    """Run select-walk with a stand-in held-claim answer; return (stdout rows, stderr,
    the calls made in order, the session dir)."""
    calls = []
    monkeypatch.setattr(we, "held_claims", lambda sid: calls.append(("held", sid)) or held)
    monkeypatch.setattr(we, "_ranked_rows", lambda: calls.append(("ranked",)) or ([_row(1)], ""))
    monkeypatch.setattr(we, "_resume_if_parked", lambda agent, sid: calls.append(("resume", agent, sid)))
    sess = tmp_path / "sessions" / SID
    sess.mkdir(parents=True)
    monkeypatch.setattr(we, "agent_session_dir", lambda agent, sid: tmp_path / "sessions" / sid)
    monkeypatch.setenv("MIND_SID", SID)
    monkeypatch.setenv("MIND_AGENT", AGENT)
    assert we._main(["select-walk", "--top", "10"]) == 0
    cap = capsys.readouterr()
    return json.loads(cap.out), cap.err, calls, sess


def test_a_held_claim_is_returned_instead_of_a_walk(tmp_path, monkeypatch, capsys):
    """2026-10-28: a Body restarted a minute after its claim, walked again, and claimed
    a second goal with the first never worked. What it holds comes back instead."""
    held = [{"goal_id": "g-900-07", "source": "world", "title": "T7",
             "claimed_at": "2026-10-28T07:07:44", "verdict": "held", "next": "work it"}]
    rows, err, calls, sess = _held_walk(tmp_path, monkeypatch, capsys, held)
    assert rows == held
    assert calls == [("held", SID), ("resume", AGENT, SID)], (
        "no ranking runs while a claim is held, and a parked Body holding it is resumed "
        "(it skipped Phase 2, where the claim IS the resume)")
    assert "HELD: this session already holds g-900-07 (claimed 2026-10-28T07:07:44)" in err
    assert "do NOT claim another goal" in err
    assert "worker_execute.py entry-brief <goal-id> --source <source>" in err, (
        "a held goal is re-read through its entry brief (g-115-15676)")
    assert "--goal-field id <goal-id> --full" not in err, "never a whole-record dump"
    assert not (sess / we.SELECT_CENSUS_FILENAME).exists(), "no walk ran, so no census"


@pytest.mark.parametrize("held, warned", [([], False), (None, True)])
def test_with_nothing_held_or_no_answer_the_walk_runs_as_before(
        tmp_path, monkeypatch, capsys, held, warned):
    rows, err, calls, sess = _held_walk(tmp_path, monkeypatch, capsys, held)
    assert [r["goal_id"] for r in rows] == ["g-900-01"]
    assert calls == [("held", SID), ("ranked",)]
    assert ("held-claim check unavailable" in err) is warned
    assert (sess / we.SELECT_CENSUS_FILENAME).exists()


def test_without_a_session_id_the_held_check_is_not_asked(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(we, "held_claims", lambda sid: calls.append(sid) or [])
    monkeypatch.setattr(we, "_ranked_rows", lambda: ([_row(1)], ""))
    monkeypatch.delenv("MIND_SID", raising=False)
    assert we._main(["select-walk", "--top", "10"]) == 0
    assert calls == []
    assert [r["goal_id"] for r in json.loads(capsys.readouterr().out)] == ["g-900-01"]


def _fake_query(tmp_path, body):
    script = tmp_path / "fake-aspirations-query.sh"
    script.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    script.chmod(0o755)
    return script


def test_held_claims_asks_by_session_and_keeps_only_in_progress_rows(tmp_path, monkeypatch):
    """The real subprocess path, against a stand-in query that records its args."""
    records = [
        {"id": "g-900-01", "source": "world", "title": "T1", "status": "in-progress",
         "claimed_at": "2026-10-28T07:07:44"},
        {"id": "g-900-02", "source": "agent", "title": "T2", "status": "completed",
         "claimed_at": "2026-10-27T01:00:00"},
        {"id": "g-900-03", "source": "agent", "title": "T3", "status": "in-progress",
         "claimed_at": "2026-10-28T08:25:33"},
    ]
    args_file = tmp_path / "args"
    monkeypatch.setattr(we, "_ASPIRATIONS_QUERY", _fake_query(
        tmp_path, f"echo \"$*\" > '{args_file}'\ncat <<'EOF'\n{json.dumps(records)}\nEOF\n"))
    rows = REAL_HELD_CLAIMS(SID)
    assert args_file.read_text(encoding="utf-8").split() == [
        "--goal-field", "claimed_by_sid", SID, "--full"]
    assert [(r["goal_id"], r["source"], r["claimed_at"], r["verdict"]) for r in rows] == [
        ("g-900-01", "world", "2026-10-28T07:07:44", "held"),
        ("g-900-03", "agent", "2026-10-28T08:25:33", "held")]


@pytest.mark.parametrize("body, expected", [
    ("echo '[]'\n", []),
    ("echo 'daemon unreachable' >&2; exit 1\n", None),
    ("echo 'not json'\n", None),
    ("echo '{\"id\": \"g-900-01\", \"status\": \"in-progress\"}'\n", None),
])
def test_held_claims_is_empty_for_nothing_held_and_None_for_no_answer(
        tmp_path, monkeypatch, body, expected):
    monkeypatch.setattr(we, "_ASPIRATIONS_QUERY", _fake_query(tmp_path, body))
    assert REAL_HELD_CLAIMS(SID) == expected


# --- 8b: a held goal its record reserves for the reducer is handed back (2026-11-21) ---

def _rec(i, role=None, sid=SID, status="in-progress", skill=None):
    return {"id": f"g-900-{i:02d}", "source": "world", "title": f"T{i}", "status": status,
            "claimed_at": "2026-11-21T00:54:54", "claimed_by": AGENT, "claimed_by_sid": sid,
            "executable_by_role": role, "skill": skill}


def _store(tmp_path, monkeypatch, held, fresh=None, release_rc=0, small=False, update_rc=0,
           runs=([], None)):
    """A stand-in store: the claimed_by_sid query answers `held`, the by-id re-read answers
    `fresh` (the same records by default), and the release writes its argv to a file and
    exits `release_rc`. The session reads as below large-context when `small`, and the field
    writer writes its argv to update-args and exits `update_rc`; both append their name to
    `order`. The board answers `runs` on open runs and logs each question to `asked`.
    Returns the release's argv file."""
    fresh = held if fresh is None else fresh
    monkeypatch.setattr(we, "_ASPIRATIONS_QUERY", _fake_query(tmp_path, (
        f"if [ \"$2\" = claimed_by_sid ]; then cat <<'EOF'\n{json.dumps(held)}\nEOF\n"
        f"else cat <<'EOF'\n{json.dumps(fresh)}\nEOF\nfi\n")))
    args, order = tmp_path / "release-args", tmp_path / "order"
    release = tmp_path / "fake-aspirations-release.sh"
    release.write_text(f"#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" > '{args}'\n"
                       f"echo release >> '{order}'\nexit {release_rc}\n", encoding="utf-8")
    release.chmod(0o755)
    monkeypatch.setattr(we, "_ASPIRATIONS_RELEASE", release)
    update = tmp_path / "fake-aspirations-update-goal.sh"
    update.write_text(f"#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" > '{tmp_path / 'update-args'}'\n"
                      f"cat > '{tmp_path / 'update-stdin'}'\n"
                      f"echo update >> '{order}'\nexit {update_rc}\n", encoding="utf-8")
    update.chmod(0o755)
    monkeypatch.setattr(we, "_ASPIRATIONS_UPDATE_GOAL", update)
    monkeypatch.setattr(we, "_small_window_session", lambda: small)

    def asked(gid, sid, agent):
        with (tmp_path / "asked").open("a", encoding="utf-8") as fh:
            fh.write(f"{gid} {sid} {agent}\n")
        return runs
    monkeypatch.setattr(we, "open_runs", asked)
    return args


def _walk_with_store(tmp_path, monkeypatch, capsys, worker=True):
    """select-walk over the real held_claims and hand-back, the store stood in by _store."""
    calls = []
    monkeypatch.setattr(we, "held_claims", REAL_HELD_CLAIMS)
    monkeypatch.setattr(we, "_ranked_rows", lambda: calls.append("ranked") or ([_row(1)], ""))
    monkeypatch.setattr(we, "_resume_if_parked", lambda agent, sid: calls.append("resume"))
    (tmp_path / "sessions" / SID).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(we, "agent_session_dir", lambda agent, sid: tmp_path / "sessions" / sid)
    monkeypatch.setenv("MIND_SID", SID)
    monkeypatch.setenv("MIND_AGENT", AGENT)
    if worker:
        monkeypatch.setenv("BODY_WM_PATH", str(tmp_path / "sessions" / "unit" / "working-memory.yaml"))
    else:
        monkeypatch.delenv("BODY_WM_PATH", raising=False)
    assert we._main(["select-walk", "--top", "10"]) == 0
    cap = capsys.readouterr()
    return json.loads(cap.out), cap.err, calls


@pytest.mark.parametrize("held", [_rec(7, role="reducer"), _rec(7, skill="/aspirations-state-update")],
                         ids=["stamped-reducer", "reducer-only-skill"])
def test_a_held_goal_its_record_reserves_for_the_reducer_is_handed_back(
        tmp_path, monkeypatch, capsys, held):
    """2026-11-21: a worker held reducer-stamped  for 19 h through 6 compactions.
    The HELD line told it to release a goal that is not its own to run, and it kept it."""
    args = _store(tmp_path, monkeypatch, [held])
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    argv = args.read_text(encoding="utf-8").splitlines()
    assert argv[:3] == ["g-900-07", "--source", "world"]
    assert argv[-2:] == ["--reason-kind", "role"]
    assert "reserves it for the reducer" in argv[argv.index("--reason") + 1]
    assert "HANDED BACK g-900-07" in err
    assert [r["goal_id"] for r in rows] == ["g-900-01"], "with nothing left held, the walk runs"
    assert calls == ["ranked"], "nothing is held any more, so no resume"


@pytest.mark.parametrize("role, word", [(None, "undetermined"), ("worker", "eligible")])
def test_a_held_goal_its_record_does_not_reserve_stays_held(tmp_path, monkeypatch, capsys, role, word):
    args = _store(tmp_path, monkeypatch, [_rec(7, role=role)])
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert not args.exists(), "only the contract-backed reducer-only verdict acts (guard-7383)"
    assert [(r["goal_id"], r["verdict"], r["role"]) for r in rows] == [("g-900-07", "held", word)]
    assert calls == ["resume"]


def test_only_a_worker_body_hands_a_held_goal_back(tmp_path, monkeypatch, capsys):
    args = _store(tmp_path, monkeypatch, [_rec(7, role="reducer")])
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys, worker=False)
    assert not args.exists(), "BODY_WM_PATH is the claim wrapper's worker discriminator too"
    assert [r["goal_id"] for r in rows] == ["g-900-07"]


@pytest.mark.parametrize("fresh", [
    [_rec(7, role="reducer", sid="another-sid")],
    [_rec(7, role="reducer", status="pending")],
    [_rec(7)],
    [],
], ids=["another-holder", "released-since", "unstamped-since", "no-record"])
def test_the_release_runs_only_on_a_fresh_read_that_this_session_holds_it(
        tmp_path, monkeypatch, capsys, fresh):
    args = _store(tmp_path, monkeypatch, [_rec(7, role="reducer")], fresh=fresh)
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert not args.exists(), "guard-5423: the release script does not check the holder"
    assert [r["goal_id"] for r in rows] == ["g-900-07"]
    assert "judge it yourself" in err


def test_a_failed_hand_back_keeps_the_goal_held_and_says_how_to_release_it(
        tmp_path, monkeypatch, capsys):
    args = _store(tmp_path, monkeypatch, [_rec(7, role="reducer")], release_rc=1)
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert args.exists(), "the release was tried"
    assert [r["goal_id"] for r in rows] == ["g-900-07"]
    assert "hand-back failed (rc=1)" in err and "--reason-kind role" in err


def test_of_two_held_goals_only_the_reserved_one_is_handed_back(tmp_path, monkeypatch, capsys):
    args = _store(tmp_path, monkeypatch, [_rec(7, role="reducer"), _rec(8)])
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert args.read_text(encoding="utf-8").splitlines()[0] == "g-900-07"
    assert [r["goal_id"] for r in rows] == ["g-900-08"]
    assert "already holds g-900-08" in err
    assert calls == ["resume"]


# --- 8c: a held goal whose record stood still through compactions (2026-11-21) -------

import held_progress as hp  # noqa: E402


def _ago(hours):
    return (_now_naive_utc() - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S")


def _unmoved(tmp_path, changed_h, compactions_h, trial=True, **rec):
    """A held record last changed `changed_h` hours ago, this session's compaction log
    (one entry per hours-ago value), and the trial file when `trial`. Returns the record."""
    sess = tmp_path / "sessions" / SID
    sess.mkdir(parents=True, exist_ok=True)
    for h in compactions_h:
        hp.record_compaction(sess, _ago(h))
    state = tmp_path / "agents" / AGENT / "session"
    state.mkdir(parents=True, exist_ok=True)
    if trial:
        (state / hp.TRIAL_FILENAME).write_text("", encoding="utf-8")
    return dict(_rec(7, **rec), last_modified=_ago(changed_h))


def _ledger(tmp_path):
    path = tmp_path / "agents" / AGENT / "session" / hp.HANDBACKS_FILENAME
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


SIX_AFTER = (7.5, 4.5, 4, 3.5, 3, 2.5, 2)  # the first is before the change and never counts


def test_a_goal_unmoved_through_six_compactions_is_handed_back(tmp_path, monkeypatch, capsys):
    """2026-11-21: a worker held a goal 12.6 h through 14 compactions, never wrote to it
    and never came back to its cycle top after the first 1.5 h."""
    held = _unmoved(tmp_path, 5, SIX_AFTER)
    args = _store(tmp_path, monkeypatch, [held])
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    argv = args.read_text(encoding="utf-8").splitlines()
    assert argv[:3] == ["g-900-07", "--source", "world"]
    assert argv[-2:] == ["--reason-kind", "other"]
    reason = argv[argv.index("--reason") + 1]
    assert "held-progress check" in reason and "compacted 6 times" in reason and len(reason) <= 500
    assert "HANDED BACK g-900-07" in err
    assert [r["goal_id"] for r in rows] == ["g-900-01"], "with nothing left held, the walk runs"
    assert calls == ["ranked"]
    assert set(_ledger(tmp_path)) == {"g-900-07"}, "the box records it, so its walk skips it"


def test_the_hand_back_tells_the_body_the_goal_is_no_longer_its_work(tmp_path, monkeypatch, capsys):
    """2026-11-24, one worker Body: after its walk handed  back, 60 of its next 129
    calls worked it, from plan steps that outlived the release."""
    held = _unmoved(tmp_path, 5, SIX_AFTER)
    _store(tmp_path, monkeypatch, [held])
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert "HANDED BACK g-900-07" in err
    assert "NOT YOURS ANY MORE: this box handed back g-900-07" in err
    assert "Remove its steps from your plan" in err


def test_the_hand_back_asks_for_one_line_for_the_next_holder_first(tmp_path, monkeypatch, capsys):
    """2026-11-26: two worker Bodies handed back  (15.1 h) and  (7.8 h)
    38 min apart, both with progress_note empty, and the next holder starts from nothing.
    The hand-back is the one moment the Body still holds what it found."""
    held = _unmoved(tmp_path, 5, SIX_AFTER)
    _store(tmp_path, monkeypatch, [held])
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    marker = "handback-" + "".join(ch for ch in held["last_modified"] if ch.isalnum()) + "-c6"
    assert (f"bash core/scripts/goal-field-append.sh --source world g-900-07 progress_note "
            f"{marker} ") in err
    assert err.index(marker) < err.index("NOT YOURS ANY MORE"), "the one write comes first"


def _claim_top_over(monkeypatch, capsys, rows, err):
    """claim-top over a walk that printed `rows` and `err`; the claim wrapper only records."""
    claims = []
    monkeypatch.setattr(we, "_walk_once", lambda top, agent: (0, json.dumps(rows), err))
    monkeypatch.setattr(we, "_claim_once", lambda *a: claims.append(a[0]) or (0, json.dumps({"id": a[0]}), ""))
    monkeypatch.setattr(we, "landed_hint", lambda goal_id, project_root=None: "")
    rc = we._main(["claim-top"])
    return rc, capsys.readouterr().out.strip().splitlines(), claims


def test_claim_top_claims_nothing_in_the_call_whose_walk_handed_a_goal_back(tmp_path, monkeypatch, capsys):
    """2026-11-29: after a hand-back, claim-top claimed the next goal in the same call, so its
    last line read CLAIMED <next>, the line worker-loop Phase 1 follows. Two hand-backs went
    straight to the next goal's entry-brief and never wrote the line (2 of 5 that day got one)."""
    held = _unmoved(tmp_path, 5, SIX_AFTER)
    _store(tmp_path, monkeypatch, [held])
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    marker = "handback-" + "".join(ch for ch in held["last_modified"] if ch.isalnum()) + "-c6"
    rc, out, claims = _claim_top_over(monkeypatch, capsys, rows, err)
    assert rc == 1 and claims == [], "the walk kept g-900-01, and this call claims nothing"
    assert out[-1].startswith("NO-CLAIM HANDBACK g-900-07: ")
    assert (f"bash core/scripts/goal-field-append.sh --source world g-900-07 progress_note {marker} "
            in out[-1]) and out[-1].endswith("Then run claim-top again: it claims the next goal")


def test_claim_top_still_claims_after_a_hand_back_that_asks_for_no_line(tmp_path, monkeypatch, capsys):
    _store(tmp_path, monkeypatch, [_rec(7, role="reducer")])
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert "HANDED BACK g-900-07" in err, "the role hand-back ran"
    rc, out, claims = _claim_top_over(monkeypatch, capsys, rows, err)
    assert (rc, claims, out[-1]) == (0, ["g-900-01"], "CLAIMED g-900-01")


def test_four_compactions_warn_and_keep_the_goal(tmp_path, monkeypatch, capsys):
    held = _unmoved(tmp_path, 5, (4.5, 4, 3.5, 3))
    args = _store(tmp_path, monkeypatch, [held])
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert not args.exists()
    assert [r["goal_id"] for r in rows] == ["g-900-07"]
    assert "PROGRESS CHECK: g-900-07" in err and "through 4 compactions" in err
    assert calls == ["resume"]


def test_six_compactions_inside_the_minimum_hours_only_warn(tmp_path, monkeypatch, capsys):
    held = _unmoved(tmp_path, 2, (1.9, 1.7, 1.5, 1.2, 1, 0.5))
    args = _store(tmp_path, monkeypatch, [held])
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert not args.exists(), f"under {hp.HANDBACK_MIN_HOURS:g} h since the change: no release"
    assert [r["goal_id"] for r in rows] == ["g-900-07"]
    assert "PROGRESS CHECK: g-900-07" in err


def test_without_the_trial_file_nothing_changes(tmp_path, monkeypatch, capsys):
    held = _unmoved(tmp_path, 5, SIX_AFTER, trial=False)
    args = _store(tmp_path, monkeypatch, [held])
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert not args.exists()
    assert [r["goal_id"] for r in rows] == ["g-900-07"]
    assert "PROGRESS CHECK" not in err and _ledger(tmp_path) == {}


def test_only_a_worker_body_hands_an_unmoved_goal_back(tmp_path, monkeypatch, capsys):
    held = _unmoved(tmp_path, 5, SIX_AFTER)
    args = _store(tmp_path, monkeypatch, [held])
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys, worker=False)
    assert not args.exists()
    assert [r["goal_id"] for r in rows] == ["g-900-07"]


@pytest.mark.parametrize("change", [
    {"last_modified": "2026-11-21T23:59:59"},
    {"claimed_by_sid": "another-sid"},
    {"status": "pending"},
    None,
], ids=["written-since", "another-holder", "released-since", "no-record"])
def test_the_unmoved_release_runs_only_on_a_fresh_read_that_confirms_it(
        tmp_path, monkeypatch, capsys, change):
    held = _unmoved(tmp_path, 5, SIX_AFTER)
    fresh = [] if change is None else [dict(held, **change)]
    args = _store(tmp_path, monkeypatch, [held], fresh=fresh)
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert not args.exists(), "guard-5423: the release script does not check the holder"
    assert [r["goal_id"] for r in rows] == ["g-900-07"]
    assert "judge it yourself" in err and _ledger(tmp_path) == {}


def test_a_failed_unmoved_release_keeps_the_goal_held(tmp_path, monkeypatch, capsys):
    held = _unmoved(tmp_path, 5, SIX_AFTER)
    args = _store(tmp_path, monkeypatch, [held], release_rc=1)
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert args.exists(), "the release was tried"
    assert [r["goal_id"] for r in rows] == ["g-900-07"]
    assert "the release failed (rc=1)" in err and _ledger(tmp_path) == {}


# --- 8c, an open run (): the holder is the one session that knows its run ---

RUN = {"goal": "g-900-07", "post": "msg-20261223-024546-unit-368", "why": "no start on the board"}


def _six_since(hours):
    return [hours - 0.2 * k for k in range(1, 7)]


@pytest.mark.parametrize("hours, kept", [(3.1, True), (8.9, True), (9, False), (20, False)])
def test_an_open_run_keeps_the_goal_held_six_hours_longer(
        tmp_path, monkeypatch, capsys, hours, kept):
    assert hp.HANDBACK_MIN_HOURS + hp.OPEN_RUN_KEEP_HOURS == 9
    args = _store(tmp_path, monkeypatch, [_unmoved(tmp_path, hours, _six_since(hours))],
                  small=True, runs=([RUN], None))
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert args.exists() is not kept
    assert [r["goal_id"] for r in rows] == (["g-900-07"] if kept else ["g-900-01"])
    assert set(_ledger(tmp_path)) == (set() if kept else {"g-900-07"})
    if kept:
        assert "g-900-07 is due for a hand-back" in err and f"{RUN['post']}: {RUN['why']}" in err
        assert "end-unit g-900-07 --source world" in err and "--open-run" in err
        assert "From 9 h on it is handed back" in err and "HANDED BACK" not in err
    else:
        reason = args.read_text(encoding="utf-8").splitlines()
        reason = reason[reason.index("--reason") + 1]
        assert f"no end of a run it opened ({RUN['post']}): end that first." in reason
        assert "large-context" in reason and reason.endswith("the command whose output shows it is ready."), "never cut short"


def test_a_board_that_gives_no_answer_keeps_no_goal_held(tmp_path, monkeypatch, capsys):
    held = _unmoved(tmp_path, 5, SIX_AFTER)
    args = _store(tmp_path, monkeypatch, [held], runs=(None, "timeout"))
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert args.exists() and "HANDED BACK g-900-07" in err
    assert "a run it opened" not in args.read_text(encoding="utf-8")


def test_the_board_is_asked_only_when_a_hand_back_is_due(tmp_path, monkeypatch, capsys):
    """The question reads a whole board, and select-walk runs at every cycle top."""
    asked = tmp_path / "asked"
    held = _unmoved(tmp_path, 5, SIX_AFTER[:5])
    _store(tmp_path, monkeypatch, [held])
    _walk_with_store(tmp_path, monkeypatch, capsys)
    assert not asked.exists(), "four compactions only warn"
    hp.record_compaction(tmp_path / "sessions" / SID, _ago(1))
    hp.record_compaction(tmp_path / "sessions" / SID, _ago(0.5))
    _store(tmp_path, monkeypatch, [held], fresh=[dict(held, claimed_by_sid="another-sid")])
    _walk_with_store(tmp_path, monkeypatch, capsys)
    assert not asked.exists(), "nor a goal this session no longer holds"
    _store(tmp_path, monkeypatch, [held])
    _walk_with_store(tmp_path, monkeypatch, capsys)
    assert asked.read_text(encoding="utf-8").splitlines() == [f"g-900-07 {SID} {AGENT}"]


# --- 8c, the routing (2026-11-27): a hand-back from a small window asks for large-context ---
# Release rows and closes, 2026-11-20 to 11-27: of 11 goals that 131k sessions handed back and
# that closed later, 200k+ sessions closed 10, and the 131k sessions that took one next mostly
# handed it back again ( three times,  twice).

def _update_argv(tmp_path):
    path = tmp_path / "update-args"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else None


def _update_stdin(tmp_path):
    path = tmp_path / "update-stdin"
    return path.read_text(encoding="utf-8") if path.exists() else None


def _release_reason(args):
    argv = args.read_text(encoding="utf-8").splitlines()
    return argv[argv.index("--reason") + 1]


def test_a_small_window_hand_back_requires_large_context_before_the_release(
        tmp_path, monkeypatch, capsys):
    held = _unmoved(tmp_path, 5, SIX_AFTER)
    args = _store(tmp_path, monkeypatch, [held], small=True)
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert _update_argv(tmp_path) == ["--source", "world", "g-900-07", "requires_capability",
                                      "--value-stdin"]
    assert _update_stdin(tmp_path) == '["large-context"]'
    assert (tmp_path / "order").read_text(encoding="utf-8").split() == ["update", "release"], (
        "written while this session still holds it, so no small window is offered it between")
    reason = _release_reason(args)
    assert "It now requires large-context" in reason and len(reason) <= 500
    assert "HANDED BACK g-900-07" in err and set(_ledger(tmp_path)) == {"g-900-07"}


def test_a_large_window_hand_back_asks_for_nothing(tmp_path, monkeypatch, capsys):
    held = _unmoved(tmp_path, 5, SIX_AFTER)
    args = _store(tmp_path, monkeypatch, [held], small=False)
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert _update_argv(tmp_path) is None
    assert "large-context" not in _release_reason(args) and "HANDED BACK g-900-07" in err


@pytest.mark.parametrize("extra", [
    {"requires_capability": ["large-context"]},
    {"requires_capability": "large-context"},
    {"verification": {"preconditions": [{"id": "pc-1", "type": "command_succeeds",
                                         "command": "true", "box_local": True}]}},
], ids=["already-a-list", "already-a-string", "per-box-work"])
def test_a_hand_back_that_needs_no_routing_writes_nothing(tmp_path, monkeypatch, capsys, extra):
    held = dict(_unmoved(tmp_path, 5, SIX_AFTER), **extra)
    args = _store(tmp_path, monkeypatch, [held], small=True)
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert _update_argv(tmp_path) is None, "per-box work stays offered to every box"
    assert args.exists() and "HANDED BACK g-900-07" in err


def test_routing_keeps_the_goals_other_requirements(tmp_path, monkeypatch, capsys):
    held = dict(_unmoved(tmp_path, 5, SIX_AFTER), requires_capability=["win32"])
    _store(tmp_path, monkeypatch, [held], small=True)
    _walk_with_store(tmp_path, monkeypatch, capsys)
    assert _update_argv(tmp_path) == ["--source", "world", "g-900-07", "requires_capability",
                                      "--value-stdin"]
    assert _update_stdin(tmp_path) == '["large-context", "win32"]'


def test_a_failed_routing_write_still_hands_back_and_claims_nothing(tmp_path, monkeypatch, capsys):
    held = _unmoved(tmp_path, 5, SIX_AFTER)
    args = _store(tmp_path, monkeypatch, [held], small=True, update_rc=1)
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert _update_argv(tmp_path) is not None, "the write was tried"
    assert "large-context" not in _release_reason(args)
    assert "HANDED BACK g-900-07" in err and set(_ledger(tmp_path)) == {"g-900-07"}


def test_a_fresh_read_that_stops_the_release_writes_no_routing(tmp_path, monkeypatch, capsys):
    held = _unmoved(tmp_path, 5, SIX_AFTER)
    _store(tmp_path, monkeypatch, [held], fresh=[dict(held, claimed_by_sid="another-sid")],
           small=True)
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert _update_argv(tmp_path) is None and "judge it yourself" in err


@pytest.mark.parametrize("caps, expected", [
    ({"git-push"}, True),
    ({"git-push", "large-context"}, False),
    (set(), False),
    (RuntimeError("probe failed"), False),
], ids=["small", "large", "unreadable-empty", "raises"])
def test_the_window_is_the_selectors_own_capability_view(monkeypatch, caps, expected):
    import _runner_capabilities as rc

    def fake():
        if isinstance(caps, Exception):
            raise caps
        return caps
    monkeypatch.setattr(rc, "load_runner_capabilities", fake)
    assert REAL_SMALL_WINDOW() is expected


# A same-id rehome leaves a `superseded` pointer under the id beside the live copy, and the
# by-id re-read returns both. The release acts on the copy that is not superseded
# (aspirations_write._find_goal), so that copy answers the fresh read. Before 2026-11-24 two
# records gave no single answer, and a rehomed goal could never be handed back.

def _pointer(held):
    return {"id": held["id"], "source": held["source"], "title": held["title"],
            "status": "superseded", "last_modified": _ago(9)}


@pytest.mark.parametrize("pointer_first", [True, False], ids=["pointer-first", "live-first"])
def test_an_unmoved_rehomed_goal_is_handed_back(tmp_path, monkeypatch, capsys, pointer_first):
    held = _unmoved(tmp_path, 5, SIX_AFTER)
    fresh = [_pointer(held), held] if pointer_first else [held, _pointer(held)]
    args = _store(tmp_path, monkeypatch, [held], fresh=fresh)
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert args.read_text(encoding="utf-8").splitlines()[:3] == ["g-900-07", "--source", "world"]
    assert "HANDED BACK g-900-07" in err and set(_ledger(tmp_path)) == {"g-900-07"}


@pytest.mark.parametrize("fresh", [
    lambda held: [held, dict(held)],
    lambda held: [_pointer(held), _pointer(held)],
    lambda held: [_pointer(held)],
], ids=["two-live", "two-pointers", "lone-pointer"])
def test_a_rehomed_goal_without_one_live_copy_stays_held(tmp_path, monkeypatch, capsys, fresh):
    held = _unmoved(tmp_path, 5, SIX_AFTER)
    args = _store(tmp_path, monkeypatch, [held], fresh=fresh(held))
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert not args.exists(), "guard-5423: the release script does not check the holder"
    assert [r["goal_id"] for r in rows] == ["g-900-07"]
    assert "judge it yourself" in err and _ledger(tmp_path) == {}


# --- 8c, the freeze (2026-11-24): a note after the first warning does not keep the goal ---

FROZEN_BASE_H = 8  # the record's last change when this claim's first warning came
AFTER_THE_NOTE = (7, 6, 5, 4, 3, 1.5)  # six after the frozen base, one after a note 2 h ago


def _frozen(tmp_path, note_h, compactions_h, freeze_trial=True):
    """A held record whose last write (a note) came `note_h` hours ago, after this claim's
    first warning froze the count's base FROZEN_BASE_H hours ago. Returns the record."""
    held = _unmoved(tmp_path, note_h, compactions_h)
    (tmp_path / "sessions" / SID / hp.FREEZE_FILENAME).write_text(json.dumps({"g-900-07": {
        "since": _ago(FROZEN_BASE_H), "claimed_at": held["claimed_at"], "at": _ago(4)}}),
        encoding="utf-8")
    if freeze_trial:
        (tmp_path / "agents" / AGENT / "session" / hp.FREEZE_TRIAL_FILENAME).write_text(
            "", encoding="utf-8")
    return held


def test_with_the_freeze_trial_a_note_after_the_first_warning_does_not_keep_the_goal(
        tmp_path, monkeypatch, capsys):
    """2026-11-24, zc-08 on : one line 14 minutes after its second warning, then
    handed back 8.9 h later."""
    held = _frozen(tmp_path, 2, AFTER_THE_NOTE)
    args = _store(tmp_path, monkeypatch, [held])
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    argv = args.read_text(encoding="utf-8").splitlines()
    reason = argv[argv.index("--reason") + 1]
    assert "compacted 6 times" in reason and "does not restart" in reason and len(reason) <= 500
    assert "HANDED BACK g-900-07" in err
    assert [r["goal_id"] for r in rows] == ["g-900-01"]


def test_without_the_freeze_trial_the_note_keeps_the_goal_as_before(tmp_path, monkeypatch, capsys):
    held = _frozen(tmp_path, 2, AFTER_THE_NOTE, freeze_trial=False)
    args = _store(tmp_path, monkeypatch, [held])
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert not args.exists(), "one compaction since the note: no warning, no release"
    assert [r["goal_id"] for r in rows] == ["g-900-07"] and "PROGRESS CHECK" not in err


def test_with_the_freeze_trial_a_write_since_the_walk_read_still_stops_the_release(
        tmp_path, monkeypatch, capsys):
    held = _frozen(tmp_path, 2, AFTER_THE_NOTE)
    args = _store(tmp_path, monkeypatch, [held], fresh=[dict(held, last_modified=_ago(0.01))])
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert not args.exists(), "guard-5423: the fresh read still compares the walk's own read"
    assert "judge it yourself" in err


def test_with_the_freeze_trial_the_first_warning_freezes_the_base(tmp_path, monkeypatch, capsys):
    held = _unmoved(tmp_path, 5, (4.5, 4, 3.5, 3))
    (tmp_path / "agents" / AGENT / "session" / hp.FREEZE_TRIAL_FILENAME).write_text(
        "", encoding="utf-8")
    _store(tmp_path, monkeypatch, [held])
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert "PROGRESS CHECK: g-900-07" in err and "does not restart" in err
    marker = json.loads((tmp_path / "sessions" / SID / hp.FREEZE_FILENAME).read_text(encoding="utf-8"))
    assert marker["g-900-07"]["since"] == held["last_modified"]
    assert marker["g-900-07"]["claimed_at"] == held["claimed_at"]


@pytest.mark.parametrize("box, hours_ago, dropped", [
    ("here", 1, True), ("elsewhere", 1, False), ("here", hp.COOLDOWN_HOURS + 1, False)])
def test_this_boxs_walk_leaves_out_what_it_handed_back(tmp_path, monkeypatch, capsys,
                                                       box, hours_ago, dropped):
    monkeypatch.setattr(we.socket, "gethostname", lambda: "here")
    state = tmp_path / "agents" / AGENT / "session"
    state.mkdir(parents=True)
    hp.record_handback(state, "g-900-01", box, _ago(hours_ago))
    monkeypatch.setattr(we, "_ranked_rows", lambda: ([_row(1), _row(2)], ""))
    (tmp_path / "sessions" / SID).mkdir(parents=True)
    monkeypatch.setattr(we, "agent_session_dir", lambda agent, sid: tmp_path / "sessions" / sid)
    monkeypatch.setenv("MIND_SID", SID)
    monkeypatch.setenv("MIND_AGENT", AGENT)
    assert we._main(["select-walk", "--top", "10"]) == 0
    cap = capsys.readouterr()
    ids = [r["goal_id"] for r in json.loads(cap.out)]
    assert ids == (["g-900-02"] if dropped else ["g-900-01", "g-900-02"])
    assert ("handed back by THIS box's held-progress check" in cap.err) is dropped


# --- 9: claim-top, Phase 1 + Phase 2 in one call () -------------------------

REAL_WALK_ONCE = we._walk_once
REAL_CLAIM_ONCE = we._claim_once
REAL_RESUME = we._resume_if_parked


def _kept(*ids, source="world"):
    return [dict(_row(i), source=source, verdict="undetermined") for i in ids]


def _refused(code, rc=1):
    """A claim the daemon refused: the wrapper prints its JSON error on stderr."""
    return rc, "", json.dumps({"error": code, "detail": f"stand-in {code}"})


def _claim_top(tmp_path, monkeypatch, capsys, kept, scorer_top="g-900-01", census=None,
               answers=None, walk=None, argv=(), resumed=None):
    """Run claim-top over a stand-in walk, claim wrapper and parked-Body resume. Returns
    (rc, stdout lines, stderr, the claims made as (goal_id, source, deviation)); the
    resumes it asked for land in `resumed` when a list is passed."""
    monkeypatch.setattr(we, "_resume_if_parked", lambda agent, sid: (
        resumed if resumed is not None else []).append((agent, sid)))
    state = tmp_path / "agents" / AGENT / "session"
    sessions = tmp_path / "agents" / AGENT / "sessions"
    state.mkdir(parents=True)
    (sessions / SID).mkdir(parents=True)
    monkeypatch.setattr(we, "agent_state_dir", lambda agent: tmp_path / "agents" / agent / "session")
    monkeypatch.setattr(we, "agent_session_dir", lambda agent, sid: sessions / sid)
    assert str(we.agent_state_dir(AGENT)).startswith(str(tmp_path))  # guard-7706
    if scorer_top:
        (state / "scorer-verdict.json").write_text(
            json.dumps({"top_goal_id": scorer_top, "ts": "2026-10-29T16:00:00"}), encoding="utf-8")
    if census is not None:
        (sessions / SID / we.SELECT_CENSUS_FILENAME).write_text(json.dumps(census), encoding="utf-8")
    walked = []
    monkeypatch.setattr(we, "_walk_once", lambda top, agent: walked.append((top, agent)) or (
        walk or (0, json.dumps(kept), "[select-walk] showing the census line\n")))
    claims, answers = [], dict(answers or {})

    def claim(goal_id, agent, source, deviation):
        claims.append((goal_id, source, deviation))
        return answers.get(goal_id, (0, json.dumps({"id": goal_id, "status": "in-progress"}), ""))

    monkeypatch.setattr(we, "_claim_once", claim)
    monkeypatch.setenv("MIND_SID", SID)
    monkeypatch.setenv("MIND_AGENT", AGENT)
    rc = we._main(["claim-top", *argv])
    cap = capsys.readouterr()
    assert len(walked) <= 1, "one walk per call: the selector is not idempotent (guard-2331)"
    return rc, cap.out.strip().splitlines(), cap.err, claims


def test_claim_top_claims_the_scorer_top_with_no_code(tmp_path, monkeypatch, capsys):
    rc, out, err, claims = _claim_top(tmp_path, monkeypatch, capsys, _kept(1, 2))
    assert rc == 0
    assert claims == [("g-900-01", "world", "")]
    assert out[-1] == "CLAIMED g-900-01", "the last line is the verdict"
    assert '"id": "g-900-01"' in "\n".join(out[:-1]), "the claimed record comes back for Phase 2.9"
    assert "showing the census line" in err, "the walk's stderr reaches the Body"


def test_claim_top_hands_an_oversized_record_over_as_its_entry_brief(tmp_path, monkeypatch, capsys):
    """: a claim response over ENTRY_BRIEF_TARGET reaches the Body as guard-7076's
    entry brief, under the harness's 30,000-char cut, with the verdict line still last."""
    note = "\n\n".join(["original " * 600]
                       + [f"[appended:b{i}]\nMIDDLE-{i} " + "w " * 2_000 for i in range(10)]
                       + ["[appended:last]\nLEDGER-END"])
    big = json.dumps({"goal": {"id": "g-900-01", "status": "in-progress", "progress_note": note}})
    assert len(big) > we.ENTRY_BRIEF_TARGET
    rc, out, _, _ = _claim_top(tmp_path, monkeypatch, capsys, _kept(1, 2),
                               answers={"g-900-01": (0, big, "")})
    text = "\n".join(out[:-1])
    assert rc == 0 and out[-1] == "CLAIMED g-900-01"
    assert text.startswith("ENTRY BRIEF g-900-01:") and "LEDGER-END" in text
    assert "MIDDLE-4" not in text, "the skipped middle stays in the store, named, not printed"
    assert len(text) < 30_000, "the brief lands whole, under the harness's 30,000-char cut"


def _response(chars):
    """A claim response of about `chars` chars whose progress_note ends LEDGER-END."""
    note = "\n\n".join(["original " * 300]
                       + [f"[appended:b{i}]\nMIDDLE-{i} " + "w " * 1_000 for i in range(60)]
                       + ["[appended:last]\nLEDGER-END"])
    doc = {"goal": {"id": "g-900-01", "status": "in-progress", "progress_note": note}}
    cut = len(json.dumps(doc)) - chars
    doc["goal"]["progress_note"] = note[cut:]
    return json.dumps(doc)


@pytest.mark.parametrize("chars, walk_chars", [(33_000, 400), (27_500, 3_000)])
def test_everything_claim_top_prints_stays_under_the_cut_with_the_verdict_last(
        tmp_path, monkeypatch, capsys, chars, walk_chars):
    """2026-11-24: the harness keeps the first 2,000 chars of an output past 30,000, and those
    were the walk's lines, so 15 of 417 claims over 48 h on 11 worker Bodies never showed the
    Body what it held. A response the old 40,000-char bound printed whole (33,000), and one that
    fits the brief's bound until the walk's own lines are counted (27,500 beside 3,000)."""
    big = _response(chars)
    assert len(big) <= 40_000 and len(big) + walk_chars > 30_000, "the old bound printed it whole"
    walk_err = ("[select-walk] a walk line. " * (walk_chars // 27))[:walk_chars - 1] + "\n"
    rc, out, err, _ = _claim_top(tmp_path, monkeypatch, capsys, _kept(1, 2),
                                 answers={"g-900-01": (0, big, "")},
                                 walk=(0, json.dumps(_kept(1, 2)), walk_err))
    assert rc == 0 and out[-1] == "CLAIMED g-900-01"
    assert len("\n".join(out)) + len(err) < 30_000, "the whole output lands under the cut"
    text = "\n".join(out[:-1])
    assert text.startswith("ENTRY BRIEF g-900-01:") and "LEDGER-END" in text


@pytest.mark.parametrize("code", ["already_claimed", "same_agent_other_session"])
def test_a_top_another_session_holds_passes_to_the_next_row_as_partner_claim(
        tmp_path, monkeypatch, capsys, code):
    rc, out, _, claims = _claim_top(tmp_path, monkeypatch, capsys, _kept(1, 2, 3),
                                    answers={"g-900-01": _refused(code)})
    assert rc == 0
    assert claims == [("g-900-01", "world", ""), ("g-900-02", "world", "partner-claim")]
    assert out[-1] == "CLAIMED g-900-02"


@pytest.mark.parametrize("code", ["goal_terminal", "goal_not_found"])
def test_a_top_that_closed_since_the_walk_rebounds(tmp_path, monkeypatch, capsys, code):
    rc, out, _, claims = _claim_top(tmp_path, monkeypatch, capsys, _kept(1, 2),
                                    answers={"g-900-01": _refused(code, rc=1)})
    assert rc == 0
    assert claims == [("g-900-01", "world", ""), ("g-900-02", "world", "no-goals-rebound")]


def test_a_top_the_walk_dropped_is_passed_by_as_self_abstention(tmp_path, monkeypatch, capsys):
    census = {"scorer_top": "g-900-01", "scorer_top_dropped": True, "scorer_top_yielded": False}
    rc, out, _, claims = _claim_top(tmp_path, monkeypatch, capsys, _kept(2, 3), census=census)
    assert rc == 0
    assert claims == [("g-900-02", "world", "self-abstention")]
    assert out[-1] == "CLAIMED g-900-02"


def test_a_top_the_wrapper_refuses_for_role_is_passed_by_as_self_abstention(
        tmp_path, monkeypatch, capsys):
    # aspirations-claim.sh's worker role pre-check refuses (rc 2, JSON error on stderr) a
    # goal stamped reducer-only after the walk kept it: the next row, as if the walk had dropped it.
    rc, out, _, claims = _claim_top(tmp_path, monkeypatch, capsys, _kept(1, 2),
                                    answers={"g-900-01": _refused("role_reducer_only", rc=2)})
    assert rc == 0
    assert claims == [("g-900-01", "world", ""), ("g-900-02", "world", "self-abstention")]
    assert out[-1] == "CLAIMED g-900-02"


@pytest.mark.parametrize("code, rc", [("no_claim", 1), ("cross_lane_refused", 2),
                                      ("lane_pin_refused", 2), ("independent_read_refused", 1)])
def test_a_top_this_box_or_lane_may_not_claim_is_passed_by_as_self_abstention(
        tmp_path, monkeypatch, capsys, code, rc):
    # : a row routed to another agent (cross_lane_refused), outside the lane pinned
    # for this one (lane_pin_refused) or in an agent queue whose runner claim is on another box
    # (no_claim) is not this Body's to claim, but the row below it is. claim-top claims that row
    # instead of ending NO-CLAIM with it untried. independent_read_refused: the daemon's
    # independent-read gate () refuses alpha on a goal tagged independent-read; the walk
    # keeps such a goal, so alpha stopped on it with every row below untried (Dec 13 research desk).
    got_rc, out, _, claims = _claim_top(tmp_path, monkeypatch, capsys, _kept(1, 2),
                                        answers={"g-900-01": _refused(code, rc=rc)})
    assert got_rc == 0
    assert claims == [("g-900-01", "world", ""), ("g-900-02", "world", "self-abstention")]
    assert out[-1] == "CLAIMED g-900-02"


def test_a_lower_row_this_box_may_not_claim_keeps_the_code_the_top_set(
        tmp_path, monkeypatch, capsys):
    # A refused row below the top passes on the code the top's own refusal set; it sets none.
    kept = _kept(1) + _kept(2, source="agent") + _kept(3)
    answers = {"g-900-01": _refused("already_claimed"), "g-900-02": _refused("no_claim")}
    rc, out, _, claims = _claim_top(tmp_path, monkeypatch, capsys, kept, answers=answers)
    assert rc == 0
    assert claims == [("g-900-01", "world", ""), ("g-900-02", "agent", "partner-claim"),
                      ("g-900-03", "world", "partner-claim")]
    assert out[-1] == "CLAIMED g-900-03"


def test_every_row_this_box_may_not_claim_is_no_claim_naming_each(tmp_path, monkeypatch, capsys):
    answers = {f"g-900-0{i}": _refused("no_claim") for i in (1, 2)}
    rc, out, _, claims = _claim_top(tmp_path, monkeypatch, capsys, _kept(1, 2, source="agent"),
                                    answers=answers)
    assert rc == 1
    assert [c[0] for c in claims] == ["g-900-01", "g-900-02"]
    assert out[-1].startswith("NO-CLAIM every kept row was refused")
    assert "g-900-01 no_claim" in out[-1] and "g-900-02 no_claim" in out[-1]


def test_a_top_the_walk_yielded_needs_no_code_its_census_sanctions_it(tmp_path, monkeypatch, capsys):
    census = {"scorer_top": "g-900-01", "scorer_top_dropped": False, "scorer_top_yielded": True}
    rc, _, _, claims = _claim_top(tmp_path, monkeypatch, capsys, _kept(2, 3), census=census)
    assert rc == 0
    assert claims == [("g-900-02", "world", "")]


def test_with_no_verdict_no_code_is_passed_the_gate_fails_open(tmp_path, monkeypatch, capsys):
    rc, out, _, claims = _claim_top(tmp_path, monkeypatch, capsys, _kept(1, 2), scorer_top=None,
                                    answers={"g-900-01": _refused("already_claimed")})
    assert rc == 0
    assert claims == [("g-900-01", "world", ""), ("g-900-02", "world", "")]


def test_the_top_is_claimed_first_and_a_row_keeps_its_own_source(tmp_path, monkeypatch, capsys):
    kept = _kept(2) + _kept(1, source="agent")
    rc, _, _, claims = _claim_top(tmp_path, monkeypatch, capsys, kept)
    assert claims == [("g-900-01", "agent", "")]


@pytest.mark.parametrize("answer, said", [
    ((2, "", "scorer-sovereignty: you claimed g-900-01 ..."), "aspirations-claim.sh exited 2"),
    (_refused("goal_id_collision"), "goal_id_collision"),
    ((1, "", "aspirations-claim.sh: daemon unreachable"), "aspirations-claim.sh exited 1"),
])
def test_any_other_refusal_stops_and_no_code_is_guessed(tmp_path, monkeypatch, capsys, answer, said):
    rc, out, _, claims = _claim_top(tmp_path, monkeypatch, capsys, _kept(1, 2),
                                    answers={"g-900-01": answer})
    assert rc == 1
    assert claims == [("g-900-01", "world", "")], "nothing past a refusal it cannot read"
    assert out[-1].startswith("NO-CLAIM g-900-01 was refused") and said in out[-1]


def test_every_row_held_elsewhere_is_no_claim_naming_the_deeper_walk(tmp_path, monkeypatch, capsys):
    answers = {f"g-900-0{i}": _refused("already_claimed") for i in (1, 2, 3)}
    rc, out, _, claims = _claim_top(tmp_path, monkeypatch, capsys, _kept(1, 2, 3), answers=answers)
    assert rc == 1
    assert [c[2] for c in claims] == ["", "partner-claim", "partner-claim"]
    assert out[-1].startswith("NO-CLAIM every kept row was refused")
    assert "claim-top --top 40" in out[-1]


def test_a_held_claim_comes_back_and_nothing_is_claimed(tmp_path, monkeypatch, capsys):
    held = [{"goal_id": "g-900-07", "source": "world", "verdict": "held", "next": "work it"}]
    rc, out, _, claims = _claim_top(tmp_path, monkeypatch, capsys, held)
    assert rc == 0
    assert claims == []
    assert out[-1] == "HELD g-900-07"


def test_an_empty_walk_is_no_claim(tmp_path, monkeypatch, capsys):
    rc, out, _, claims = _claim_top(tmp_path, monkeypatch, capsys, [])
    assert (rc, claims) == (1, [])
    assert out[-1].startswith("NO-CLAIM the walk kept no row")


@pytest.mark.parametrize("walk", [(3, "", "select-walk: goal-selector.sh select exited 1\n"),
                                  (0, "not json", ""), (0, '{"rows": []}', "")])
def test_a_failed_walk_is_a_plumbing_fault_not_an_empty_queue(tmp_path, monkeypatch, capsys, walk):
    rc, out, _, claims = _claim_top(tmp_path, monkeypatch, capsys, None, walk=walk)
    assert (rc, claims) == (3, [])
    assert out[-1].startswith("NO-CLAIM select-walk")


def test_dry_run_names_the_claim_and_makes_none(tmp_path, monkeypatch, capsys):
    census = {"scorer_top": "g-900-01", "scorer_top_dropped": True}
    rc, out, _, claims = _claim_top(tmp_path, monkeypatch, capsys, _kept(2, 3), census=census,
                                    argv=["--dry-run"])
    assert (rc, claims) == (0, [])
    assert out[-1] == "WOULD-CLAIM g-900-02 --source world --deviation self-abstention"


def test_claim_top_refuses_top_zero(capsys):
    assert we._main(["claim-top", "--top", "0"]) == 2


def test_a_claim_or_a_held_goal_resumes_a_parked_body_first(tmp_path, monkeypatch, capsys):
    """worker-loop Phase 2: on a parked Body the claim IS the resume, before any execution;
    without it the park gate ends every later re-entry until the park comes due."""
    resumed = []
    rc, out, _, _ = _claim_top(tmp_path, monkeypatch, capsys, _kept(1, 2), resumed=resumed)
    assert (rc, out[-1], resumed) == (0, "CLAIMED g-900-01", [(AGENT, SID)])
    held = [{"goal_id": "g-900-07", "source": "world", "verdict": "held"}]
    resumed = []
    rc, out, _, _ = _claim_top(tmp_path / "held", monkeypatch, capsys, held, resumed=resumed)
    assert (rc, out[-1], resumed) == (0, "HELD g-900-07", [(AGENT, SID)])


@pytest.mark.parametrize("answers, argv", [({"g-900-01": _refused("goal_id_collision")}, ()),
                                           ({}, ("--dry-run",))])
def test_no_claim_and_a_dry_run_resume_nothing(tmp_path, monkeypatch, capsys, answers, argv):
    resumed = []
    _claim_top(tmp_path, monkeypatch, capsys, _kept(1), answers=answers, argv=argv, resumed=resumed)
    assert resumed == []


@pytest.mark.parametrize("said, steps", [
    ("resumed", ["body-manifest.py", "stop-reason-record.py"]),
    ("not-parked", ["body-manifest.py"]),
    ("no-forked-wm", ["body-manifest.py"]),
])
def test_the_stop_reason_is_cleared_only_after_a_real_resume(monkeypatch, capsys, said, steps):
    seen = []

    class Done:
        returncode, stderr = 0, ""

        def __init__(self, stdout):
            self.stdout = stdout

    def run(argv, **kw):
        seen.append(argv)
        return Done(said + "\n" if argv[1].endswith("body-manifest.py") else "")

    monkeypatch.setattr(we.subprocess, "run", run)
    REAL_RESUME(AGENT, SID)
    assert [Path(a[1]).name for a in seen] == steps
    assert seen[0][2:] == ["resume", "--sid", SID, "--agent", AGENT]
    if len(seen) > 1:
        assert seen[1][2:] == ["--clear", "--agent", AGENT]
    assert f"body-manifest resume: {said}" in capsys.readouterr().err


def test_no_session_no_resume(monkeypatch):
    monkeypatch.setattr(we.subprocess, "run", lambda *a, **k: pytest.fail("no SID, no resume"))
    REAL_RESUME(AGENT, "")


def test_the_walk_and_the_claim_run_as_phase_1_and_phase_2_run_them(monkeypatch):
    """The call shapes, pinned (guard-920): select-walk --top N, then the claim wrapper with
    --start, and --deviation only when there is a code."""
    seen = []

    class Done:
        returncode, stdout, stderr = 0, "[]", ""

    monkeypatch.setattr(we.subprocess, "run", lambda argv, **kw: seen.append(argv) or Done())
    REAL_WALK_ONCE(10, AGENT)
    REAL_CLAIM_ONCE("g-900-01", AGENT, "world", "")
    REAL_CLAIM_ONCE("g-900-02", AGENT, "agent", "partner-claim")
    assert seen[0][1].endswith("worker_execute.py")
    assert seen[0][2:] == ["select-walk", "--top", "10", "--agent", AGENT]
    assert seen[1][-6].endswith("aspirations-claim.sh")
    assert seen[1][-5:] == ["g-900-01", AGENT, "--source", "world", "--start"]
    assert seen[2][-7:] == ["g-900-02", AGENT, "--source", "agent", "--start",
                            "--deviation", "partner-claim"]


# --- 8c, hours alone never hand a goal back ---------------------------------------------------
#
# A time arm (the hours since the base warning and handing back on their own) was trialled
# 2026-11-25 and retired 2026-11-26; held_progress.py says why. This pins the count alone: a
# goal unmoved 7 h through three compactions stays held, unwarned.

THREE_IN_SEVEN = (6, 4, 1.5)  # three compactions after a change 7 h ago


def test_a_goal_unmoved_seven_hours_through_three_compactions_stays_held_unwarned(
        tmp_path, monkeypatch, capsys):
    held = _unmoved(tmp_path, 7, THREE_IN_SEVEN)
    args = _store(tmp_path, monkeypatch, [held])
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert not args.exists(), "three compactions are under the count's warning"
    assert [r["goal_id"] for r in rows] == ["g-900-07"] and "PROGRESS CHECK" not in err


# --- 8c, the content base (2026-11-28): a write that changes nothing restarts no count ---------
# 2026-11-27, one worker Body: it re-sent "status in-progress" on the goal it held 23 times in
# 18 h. Each write moved last_modified, the count never passed 3 of the session's 8 compactions,
# and a goal whose wait had ended a day earlier was never handed back.

def _three_more_compactions(tmp_path):
    for h in (3, 2.5, 2):
        hp.record_compaction(tmp_path / "sessions" / SID, _ago(h))


def test_a_held_goal_rewritten_unchanged_is_still_handed_back(tmp_path, monkeypatch, capsys):
    held = _unmoved(tmp_path, 5, (4.5, 4, 3.5))
    args = _store(tmp_path, monkeypatch, [held])
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert not args.exists() and [r["goal_id"] for r in rows] == ["g-900-07"]
    assert "content_fp" not in rows[0], "the fingerprint is the walk's own, not printed to the Body"
    _three_more_compactions(tmp_path)
    args = _store(tmp_path, monkeypatch, [dict(held, last_modified=_ago(0.1))])
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert "HANDED BACK g-900-07" in err, err
    assert "compacted 6 times" in args.read_text(encoding="utf-8")


def test_a_held_goal_whose_content_moved_starts_its_count_again(tmp_path, monkeypatch, capsys):
    held = _unmoved(tmp_path, 5, (4.5, 4, 3.5))
    _store(tmp_path, monkeypatch, [held])
    _walk_with_store(tmp_path, monkeypatch, capsys)
    _three_more_compactions(tmp_path)
    noted = dict(held, last_modified=_ago(0.1), progress_note="unit 2: the PR merged")
    args = _store(tmp_path, monkeypatch, [noted])
    rows, err, calls = _walk_with_store(tmp_path, monkeypatch, capsys)
    assert not args.exists() and [r["goal_id"] for r in rows] == ["g-900-07"]
    assert "PROGRESS CHECK" not in err and "HANDED BACK" not in err


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))


# --- : a pinned lane's rows below the cut ----------------------------

def test_a_pinned_lane_row_below_the_cut_is_listed_with_its_rank():
    """Only rows the walk would not have dropped anyway are listed; rows inside the
    cut are already census rows."""
    ranked = ([_row(0, lane_in=True)] + [_row(i) for i in range(1, 45)]
              + [_row(45, lane_in=True),
                 _row(46, lane_in=True, not_due_release_at="2026-01-01T00:00:00"),
                 _row(47, lane_in=True, skill="/reflect"), _row(48)])
    kept, census = we.worker_view(ranked, 40)
    assert len(kept) == 40 and kept[0]["goal_id"] == "g-900-00"
    assert census["lane_below_cut"] == [
        {"goal_id": "g-900-45", "source": "world", "verdict": "undetermined", "rank": 46}]
    assert we.worker_view([_row(0, lane_in=True), _row(1)], 40)[1]["lane_below_cut"] == []


def test_a_pinned_lane_goal_ranked_below_the_census_refuses_the_supply_park(
        tmp_path, monkeypatch, capsys):
    """The only in-lane goal ranks 46th, below the 40-row supply census: declining all
    40 census rows is not enough to park until that goal is answered too."""
    sess = _worker_body(tmp_path, monkeypatch)
    ranked = [_row(i) for i in range(45)] + [_row(45, lane_in=True)] + [_row(i) for i in range(46, 60)]
    kept, census = we.worker_view(ranked, we.SUPPLY_WALK_MIN)
    we.write_select_census(census, sess)
    declines = [a for r in kept for a in ("--decline", f"{r['goal_id']}=outside the lane")]
    rc, out, err = _park(capsys, "--supply-gap", *declines)
    assert (rc, out.strip()) == (5, "refused") and _state(tmp_path) == "active"
    assert "g-900-45 is in this agent's pinned lane, ranked 46" in err and "g-900-46" not in err
    assert "--source world --start --deviation self-abstention" in err
    rc, out, _ = _park(capsys, "--supply-gap", *declines,
                       "--decline", "g-900-45=needs a live session on another box")
    assert rc == 0 and _state(tmp_path) == "parked"
    assert "1 pinned-lane row(s) below the cut" in out
