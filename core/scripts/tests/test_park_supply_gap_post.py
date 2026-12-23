#!/usr/bin/env python3
"""Pins for the supply-gap park's own board post ().

THE DEFECT: candidate grooming promotes a non-HIGH candidate on supply only when it
cites a worker park post from the last 6 h by its message id (groom.py
check_necessity), and that post was a step the model typed from the convention. On
2026-12-14 a worker Body parked awaiting supply at 11:09Z and posted nothing, so none
of the candidates routed to its agent could be promoted for it.

THE CONTRACT PINNED HERE:
  1. A first `park --supply-gap` (verdict `parked`) posts exactly once, as the parking
     agent, carrying the census line and one count per decline reason, and prints
     `park-post: <msg-id>` after the census line.
  2. `already-parked`, a refused park and a park without --supply-gap post nothing.
  3. A poster that fails or raises leaves the park written and the exit code 0, and the
     park prints the failure and the text to post by hand.
  4. The poster runs board-post.sh through bash_cmd with MIND_AGENT taken from --agent
     (guard-1322), the text on stdin and a timeout; under pytest it never spawns, so no
     test reaches the live board (guard-708).
  5. The text is one line with no @ token (rb-2590); long reasons are cut, and past 6
     reasons or 3 ids per reason the rest are counted. One reason over 10 or more rows opens
     the post as a limit, not as a shortage of goals (g-353-13736).
  6. The convention tells the model the park posts, and no longer tells it to post.
  7. g-353-13772: a posted park records its message id beside the select census
     (PARK_POST_FILENAME), which the park-time supply pull cites and spends; a failed
     post clears an older record, an id that is not this agent's is not recorded, and
     no record failure changes the park or its stdout.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

import worker_execute as we  # noqa: E402

CONV = (CORE_SCRIPTS.parent / "config" / "conventions"
        / "worker-loop-rare-branches.md").read_text(encoding="utf-8")


def _load_body_manifest():
    spec = importlib.util.spec_from_file_location("body_manifest_park_post",
                                                  CORE_SCRIPTS / "body-manifest.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bm = _load_body_manifest()
SID = "worker-sid-13735"
AGENT = "foxtrot"
MSG_ID = "msg-20261214-120000-foxtrot-001"


def _census(rows=(), top=40):
    ts = (datetime.now(timezone.utc).replace(tzinfo=None)
          - timedelta(seconds=60)).strftime("%Y-%m-%dT%H:%M:%S")
    return {"ts": ts, "top": top, "walked": top, "eligible": 0, "undetermined": len(rows),
            "reducer_only_skipped": 0,
            "rows": [{"goal_id": g, "verdict": "undetermined"} for g in rows]}


def _worker_body(tmp_path, monkeypatch, rows=()):
    adir = tmp_path / "agents" / AGENT
    (adir / "session").mkdir(parents=True)
    (adir / "session" / "running-session-id").write_text("reducer-sid-9\n", encoding="utf-8")
    (adir / "session" / "working-memory.yaml").write_bytes(b"slot: x\n")
    bm.write_manifest(SID, AGENT, project_root=tmp_path, role="worker")
    monkeypatch.setattr(bm, "_project_root", lambda: tmp_path)
    sess = adir / "sessions" / SID
    (sess / we.SELECT_CENSUS_FILENAME).write_text(json.dumps(_census(rows)), encoding="utf-8")
    return sess


def _state(tmp_path):
    return bm.read_manifest(SID, AGENT, project_root=tmp_path)["body_state"]


def _park(capsys, *extra):
    rc = bm.main(["park", "--sid", SID, "--agent", AGENT, *extra])
    cap = capsys.readouterr()
    return rc, cap.out.strip().splitlines(), cap.err


def _poster(monkeypatch, answer=(True, MSG_ID)):
    """Stub the I/O seam; record each call. `answer` may be an exception to raise."""
    calls = []

    def fake(agent, text):
        calls.append((agent, text))
        if isinstance(answer, BaseException):
            raise answer
        return answer
    monkeypatch.setattr(bm, "_post_park_finding", fake)
    return calls


DECLINES = ["--decline", "g-900-01=needs the Studio box",
            "--decline", "g-900-02=reducer-only plan write",
            "--decline", "g-900-03=needs the Studio box"]


# --- 1: a first supply park posts once ---------------------------------------------

def test_a_first_supply_park_posts_once_with_the_census_and_the_reasons(
        tmp_path, monkeypatch, capsys):
    _worker_body(tmp_path, monkeypatch, rows=["g-900-01", "g-900-02", "g-900-03"])
    calls = _poster(monkeypatch)
    rc, lines, _ = _park(capsys, "--supply-gap", *DECLINES)
    assert rc == 0 and lines[0] == "parked" and _state(tmp_path) == "parked"
    assert lines[1].startswith("select census --top 40:") and lines[1].endswith("declined 3")
    assert lines[2] == f"park-post: {MSG_ID}" and len(lines) == 3
    assert len(calls) == 1
    agent, text = calls[0]
    assert agent == AGENT
    assert text.startswith("SELECT returned no eligible goal; this Body (sid worker-s) PARKED")
    assert lines[1] in text, "the post carries the census line park printed"
    assert ('Declines by reason (2 distinct): 2 x "needs the Studio box" (g-900-01, g-900-03); '
            '1 x "reducer-only plan write" (g-900-02).') in text


def test_an_empty_walk_posts_with_no_decline_breakdown(tmp_path, monkeypatch, capsys):
    _worker_body(tmp_path, monkeypatch, rows=[])
    calls = _poster(monkeypatch)
    rc, lines, _ = _park(capsys, "--supply-gap")
    assert rc == 0 and lines[0] == "parked" and lines[-1] == f"park-post: {MSG_ID}"
    (_, text), = calls
    assert text.endswith("declined 0.") and "Declines by reason" not in text


# --- 2: no post on a re-park, a refusal, or a non-supply park ------------------------

def test_a_re_park_posts_nothing(tmp_path, monkeypatch, capsys):
    _worker_body(tmp_path, monkeypatch, rows=["g-900-01"])
    calls = _poster(monkeypatch)
    rc, lines, _ = _park(capsys, "--supply-gap", "--decline", "g-900-01=a")
    assert rc == 0 and lines[0] == "parked" and len(calls) == 1
    rc, lines, _ = _park(capsys, "--supply-gap", "--decline", "g-900-01=a")
    assert rc == 0 and lines[0] == "already-parked"
    assert len(calls) == 1 and not any(ln.startswith("park-post:") for ln in lines)


def test_a_refused_supply_park_posts_nothing(tmp_path, monkeypatch, capsys):
    _worker_body(tmp_path, monkeypatch, rows=["g-900-01", "g-900-02"])
    calls = _poster(monkeypatch)
    rc, lines, err = _park(capsys, "--supply-gap", "--decline", "g-900-01=a")
    assert (rc, lines) == (5, ["refused"]) and "g-900-02 is undetermined" in err
    assert calls == [] and _state(tmp_path) == "active"


def test_a_park_without_supply_gap_posts_nothing(tmp_path, monkeypatch, capsys):
    """Negative control: the Phase 0.5 park keeps its own post step in the sequence."""
    _worker_body(tmp_path, monkeypatch)
    calls = _poster(monkeypatch)
    rc, lines, _ = _park(capsys)
    assert (rc, lines) == (0, ["parked"]) and calls == []


# --- 3: a failed post never changes the park ----------------------------------------

@pytest.mark.parametrize("answer, detail", [
    ((False, "board-post.sh rc=1: boom"), "board-post.sh rc=1: boom"),
    (RuntimeError("daemon gone"), "RuntimeError: daemon gone"),
])
def test_a_failed_post_leaves_the_park_and_prints_the_text_to_post(
        tmp_path, monkeypatch, capsys, answer, detail):
    _worker_body(tmp_path, monkeypatch, rows=["g-900-01"])
    _poster(monkeypatch, answer)
    rc, lines, _ = _park(capsys, "--supply-gap", "--decline", "g-900-01=a")
    assert rc == 0 and lines[0] == "parked" and _state(tmp_path) == "parked"
    assert lines[2].startswith(f"park-post: FAILED ({detail}); post the next line once by hand")
    assert "--tags supply-gap,body-parked" in lines[2]
    assert lines[3].startswith("SELECT returned no eligible goal") and len(lines) == 4


def test_a_text_builder_that_raises_still_leaves_the_park(tmp_path, monkeypatch, capsys):
    _worker_body(tmp_path, monkeypatch, rows=["g-900-01"])
    calls = _poster(monkeypatch)

    def broken(*_a, **_k):
        raise ValueError("bad census")
    monkeypatch.setattr(bm, "supply_park_post_text", broken)
    rc, lines, _ = _park(capsys, "--supply-gap", "--decline", "g-900-01=a")
    assert rc == 0 and lines[0] == "parked" and _state(tmp_path) == "parked"
    assert lines[-1].startswith("park-post: FAILED (ValueError: bad census)") and calls == []


# --- 4: the poster itself -------------------------------------------------------------

class _Run:
    def __init__(self, rc=0, out=f"{MSG_ID}\n", err="", raises=None):
        self.rc, self.out, self.err, self.raises, self.calls = rc, out, err, raises, []

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        if self.raises is not None:
            raise self.raises
        return subprocess.CompletedProcess(argv, self.rc, stdout=self.out, stderr=self.err)


def test_the_poster_runs_board_post_as_the_parking_agent(monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("MIND_AGENT", "bravo")
    run = _Run()
    monkeypatch.setattr(subprocess, "run", run)
    assert bm._post_park_finding("foxtrot", "the text") == (True, MSG_ID)
    (argv, kw), = run.calls
    assert argv[1:] == [(bm.SCRIPT_DIR / "board-post.sh").as_posix(), "--channel",
                        "coordination", "--type", "finding", "--tags", "supply-gap,body-parked"]
    assert argv[0] != "bash", "guard-580: bash_cmd resolves bash, never a bare argv[0]"
    assert kw["env"]["MIND_AGENT"] == "foxtrot", "the author is the parking agent (guard-1322)"
    assert kw["input"] == "the text" and kw["timeout"] == bm.PARK_POST_TIMEOUT_SECONDS


@pytest.mark.parametrize("run, expected", [
    (_Run(rc=1, out="", err="Error: refused\n"), (False, "board-post.sh rc=1: Error: refused")),
    (_Run(rc=0, out="", err=""), (False, "board-post.sh rc=0: ")),
    (_Run(raises=subprocess.TimeoutExpired("bash", 60)), (False, "board-post.sh TimeoutExpired")),
    (_Run(raises=OSError("no bash")), (False, "board-post.sh OSError")),
])
def test_the_poster_returns_every_failure_and_never_raises(monkeypatch, run, expected):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(subprocess, "run", run)
    assert bm._post_park_finding("foxtrot", "the text") == expected


def test_under_pytest_the_poster_never_spawns(monkeypatch):
    assert bm.os.environ.get("PYTEST_CURRENT_TEST"), "pytest sets it for every test"

    def forbidden(*_a, **_k):
        raise AssertionError("a test reached the live board-post.sh")
    monkeypatch.setattr(subprocess, "run", forbidden)
    assert bm._post_park_finding("foxtrot", "the text") == (False, "not posted under pytest")


# --- 5: the text --------------------------------------------------------------------

def test_the_text_is_one_line_with_no_at_token_and_long_reasons_cut():
    text = bm.supply_park_post_text(
        "abcdefgh-1234", "census line",
        ["g-1=ask @alpha\nabout it", "g-2=" + "x" * 300])
    assert "\n" not in text and "@" not in text and "(sid abcdefgh)" in text
    assert '"ask (at)alpha about it" (g-1)' in text
    cut = "x" * (bm._PARK_POST_REASON_CHARS - 3) + "..."
    assert f'1 x "{cut}" (g-2)' in text and "x" * bm._PARK_POST_REASON_CHARS not in text


def test_past_six_reasons_and_three_ids_the_rest_are_counted():
    args = [f"g-{i}=same" for i in range(5)] + [f"h-{i}=reason {i}" for i in range(7)]
    text = bm.supply_park_post_text("s", "census line", args)
    assert "Declines by reason (8 distinct): " in text
    assert '5 x "same" (g-0, g-1, g-2, +2 more)' in text
    assert '1 x "reason 4" (h-4)' in text and "reason 5" not in text and "reason 6" not in text
    assert text.endswith("; +2 more reason(s) over 2 row(s).")


def test_the_last_decline_of_a_goal_wins_as_in_the_gate():
    text = bm.supply_park_post_text("s", "census line", ["g-1=first", "g-1=second"])
    assert '1 x "second" (g-1)' in text and "first" not in text


def test_one_reason_over_a_real_walk_opens_with_the_limit_not_with_no_goal():
    """: 40 committed goals declined for one login limit read as a shortage."""
    args = [f"g-{i}=login ends about 21:45Z (msg-1)" for i in range(40)]
    text = bm.supply_park_post_text("abcdefgh-1234", "census line", args)
    assert text.startswith("PARKED ON ONE LIMIT, not for lack of goals: this Body (sid abcdefgh) "
                           'declined all 40 goals it walked for one reason, "login ends about '
                           '21:45Z (msg-1)".')
    assert "no eligible goal" not in text and "awaiting supply" not in text
    assert " census line. " in text and "(g-0, g-1, g-2, +37 more)" in text and "\n" not in text


@pytest.mark.parametrize("args", [
    [f"g-{i}=same" for i in range(bm._PARK_POST_ONE_LIMIT_ROWS - 1)],   # few goals: a real shortage
    [f"g-{i}=same" for i in range(40)] + ["h-1=another reason"],        # more than one reason
])
def test_a_short_walk_or_a_second_reason_still_opens_as_a_shortage(args):
    text = bm.supply_park_post_text("s", "census line", args)
    assert text.startswith("SELECT returned no eligible goal; this Body (sid s) PARKED awaiting supply")
    assert "ONE LIMIT" not in text


# --- 6: the convention ----------------------------------------------------------------

def test_the_convention_says_the_supply_park_posts_and_drops_the_typed_post():
    section = CONV.split("## Park awaiting supply", 1)[1].split("\n## ", 1)[0]
    assert "THE PARK WRITES ITS OWN POST" in section
    assert "SKIP THE SEQUENCE'S POST STEP" in section
    assert "`park-post: FAILED (...)`" in section and "`already-parked` posts nothing" in section
    assert "census line park prints, board tags" not in CONV, "the typed-post instruction is back"


# --- 7: the park records its post for the supply pull () --------------------

def _record(tmp_path):
    p = tmp_path / "agents" / AGENT / "sessions" / SID / bm.PARK_POST_FILENAME
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def test_a_posted_park_records_its_post_beside_the_census(tmp_path, monkeypatch, capsys):
    sess = _worker_body(tmp_path, monkeypatch, rows=["g-900-01"])
    _poster(monkeypatch)
    rc, lines, err = _park(capsys, "--supply-gap", "--decline", "g-900-01=a")
    assert rc == 0 and lines[-1] == f"park-post: {MSG_ID}" and "not recorded" not in err
    doc = _record(tmp_path)
    assert doc["msg_id"] == MSG_ID and doc["recorded_at"] and "pulled" not in doc
    assert (sess / bm.PARK_POST_FILENAME).parent == (sess / we.SELECT_CENSUS_FILENAME).parent


def test_a_re_park_keeps_the_record(tmp_path, monkeypatch, capsys):
    _worker_body(tmp_path, monkeypatch, rows=["g-900-01"])
    calls = _poster(monkeypatch)
    _park(capsys, "--supply-gap", "--decline", "g-900-01=a")
    _rc, lines, _ = _park(capsys, "--supply-gap", "--decline", "g-900-01=a")
    assert lines[0] == "already-parked" and len(calls) == 1
    assert _record(tmp_path)["msg_id"] == MSG_ID


def test_a_failed_post_clears_an_older_record(tmp_path, monkeypatch, capsys):
    sess = _worker_body(tmp_path, monkeypatch, rows=["g-900-01"])
    (sess / bm.PARK_POST_FILENAME).write_text(json.dumps({"msg_id": MSG_ID}), encoding="utf-8")
    _poster(monkeypatch, (False, "board-post.sh rc=1: boom"))
    rc, lines, err = _park(capsys, "--supply-gap", "--decline", "g-900-01=a")
    assert rc == 0 and lines[0] == "parked" and _record(tmp_path) is None
    assert "not recorded" not in err


@pytest.mark.parametrize("detail", [
    "msg-20261214-120000-bravo-001",     # another author's message
    "posted",                            # not a message id at all
    "msg-20261214-120000-foxtrot-x",     # no sequence number
])
def test_a_post_id_that_is_not_this_agents_message_is_not_recorded(tmp_path, monkeypatch,
                                                                   capsys, detail):
    _worker_body(tmp_path, monkeypatch, rows=["g-900-01"])
    _poster(monkeypatch, (True, detail))
    rc, lines, err = _park(capsys, "--supply-gap", "--decline", "g-900-01=a")
    assert rc == 0 and lines[-1] == f"park-post: {detail}", "stdout is unchanged"
    assert _record(tmp_path) is None
    assert (f"park-post: not recorded for the supply pull ({detail!r} is not a board "
            f"message id by {AGENT})") in err


def test_a_record_that_cannot_be_written_leaves_the_park(tmp_path, monkeypatch, capsys):
    _worker_body(tmp_path, monkeypatch, rows=["g-900-01"])
    _poster(monkeypatch)
    real = bm._write_atomic

    def failing(target, body):
        if target.name == bm.PARK_POST_FILENAME:
            raise OSError("disk full")
        return real(target, body)
    monkeypatch.setattr(bm, "_write_atomic", failing)
    rc, lines, err = _park(capsys, "--supply-gap", "--decline", "g-900-01=a")
    assert rc == 0 and lines[0] == "parked" and _state(tmp_path) == "parked"
    assert lines[-1] == f"park-post: {MSG_ID}"
    assert "park-post: not recorded for the supply pull (OSError: disk full)" in err


def test_the_record_the_park_writes_is_the_one_the_supply_pull_cites(tmp_path, monkeypatch,
                                                                     capsys):
    """The seam: precheck-eval reads the record beside the census the park walked."""
    sess = _worker_body(tmp_path, monkeypatch, rows=["g-900-01"])
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    fresh = f"msg-{now - timedelta(minutes=5):%Y%m%d-%H%M%S}-{AGENT}-001"
    _poster(monkeypatch, (True, fresh))
    _park(capsys, "--supply-gap", "--decline", "g-900-01=a")
    spec = importlib.util.spec_from_file_location("precheck_eval_park_post",
                                                  CORE_SCRIPTS / "precheck-eval.py")
    pe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pe)
    monkeypatch.setattr(pe, "_shelved_goal_ids", lambda: (set(), None))
    census = str(sess / we.SELECT_CENSUS_FILENAME)
    cand = {"goal_id": "g-900-09", "id": "g-900-09", "priority": "MEDIUM",
            "intended_agent": AGENT, "executable_by_role": "worker",
            "created_at": "2026-12-01T00:00:00"}
    g, info, doc = pe._supply_pull([cand], census, AGENT)
    assert g is cand and info["reason"] == f"NECESSITY supply cites {fresh}"
    assert pe._mark_park_post_pulled(census, doc, "g-900-09", "world") is None
    assert pe._park_post_cite(census, AGENT, now) == (
        None, f"park post {fresh} already pulled g-900-09")
