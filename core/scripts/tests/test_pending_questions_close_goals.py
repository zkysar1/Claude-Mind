"""test_pending_questions_close_goals.py — the closer closes question GOALS ( u2b).

A question filed through pending-questions-add.sh is a goal, so
pending_questions_close.py looks the id up in the goal store: it appends a
``CLOSED by <who> at <ts>: <why>`` line to the goal's outcome_note (an append,
never a replace) and completes the goal. When no goal carries the id it exits 3 and
writes nothing: the YAML branch (the old TRANSITIONAL path, with its own test file)
was removed at u7b-2, and test_pending_questions_yaml_writers.py keeps it from
coming back.

Pinned here:
  1. The sequence and the argv shapes of the three sibling scripts it drives
     (the fake below ASSERTS each shape, so a changed call fails here, not in prod).
  2. ``--answered-by`` is free text and rides only in the note; complete-by gets
     the real closing agent (MIND_AGENT), because it registers the name it is given.
  3. Idempotent: terminal goal -> already_terminal, nothing written; a retry after a
     failed complete leaves ONE closing line.
  4. FAIL CLOSED: an unreadable goal store is exit 4, never the not-found exit 3; no
     goal at all is exit 3 with nothing written.
  5. The write is read back from the goal store, not trusted from the write echo.
  6. ``--amend`` is refused on a terminal goal (the amendment would not outlive the
     goal), and the refusal names the decisions channel.
  7. The line it writes is the line the reader parses (round trip).
  8. The REAL endpoints accept the note-then-complete sequence on a question goal
     (user participant + human_blocked defer) with no override.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
for _p in (SCRIPT_DIR, CORE_SCRIPTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from test_pending_questions_add import Sandbox as AddSandbox, _find_goal, _make_world  # noqa: E402
from test_pending_questions_read_goals import Reader, filed_body, record  # noqa: E402

# PQ_CLOSE_UNDER_TEST points the suite at a scratch copy of the closer; mutation
# controls run that way so the shipped script is never edited.
_TARGET = os.environ.get("PQ_CLOSE_UNDER_TEST") or str(CORE_SCRIPTS / "pending_questions_close.py")
_spec = importlib.util.spec_from_file_location("pending_questions_close_under_test", _TARGET)
pqc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pqc)

QID = "pq-x"
ORIGIN = "pending_question:" + QID


class FakeScripts:
    """In-memory stand-in for the three goal scripts, replacing pqc._sh.

    It asserts the argv shape of each call (the shapes the real scripts document),
    so the closer cannot drift from them unnoticed.
    """

    def __init__(self, goals):
        self.goals = {g["goal_id"]: dict(g) for g in goals}
        self.calls = []
        self.query_fail = None       # rc!=0 stderr text
        self.query_raw = None        # replace the JSON the query prints
        self.append_fail = False
        self.complete_fail = False
        self.complete_noop = False   # claims success, changes nothing

    def writes(self):
        return [c for c in self.calls if c[0] != "aspirations-query.sh"]

    def __call__(self, script, *argv):
        self.calls.append((script, list(argv)))
        if script == "aspirations-query.sh":
            assert argv[0] == "--goal-field" and argv[1] == "origin_signal" and argv[-1] == "--full", argv
            if self.query_fail:
                return 1, "", self.query_fail
            if self.query_raw is not None:
                return 0, self.query_raw, ""
            rows = [g for g in self.goals.values() if g.get("origin_signal") == argv[2]]
            return 0, json.dumps(rows), ""
        if script == "goal-field-append.sh":
            assert argv[0] == "--source" and argv[5] == "--value-file", argv
            src, gid, field, marker, path = argv[1], argv[2], argv[3], argv[4], argv[6]
            assert field == "outcome_note"
            if self.append_fail:
                return 2, "", "append refused"
            g = self.goals[gid]
            sentinel = "[appended:%s]" % marker
            cur = g.get("outcome_note") or ""
            if sentinel in cur.splitlines():
                return 0, "", ""
            text = Path(path).read_text(encoding="utf-8")
            g["outcome_note"] = (cur + "\n" if cur else "") + text + "\n" + sentinel
            return 0, "{}", ""
        if script == "aspirations-complete-by.sh":
            assert argv[2] == "--source", argv
            gid, agent = argv[0], argv[1]
            if self.complete_fail:
                return 1, "", "daemon refused"
            if not self.complete_noop:
                self.goals[gid].update(status="completed", completed_by=agent,
                                       completed_at="2026-10-24T16:41:00")
            return 0, "{}", ""
        raise AssertionError("unexpected script " + script)


def goal(status="pending", gid="g-100-42", **extra):
    g = {"goal_id": gid, "id": gid, "status": status, "origin_signal": ORIGIN,
         "source": "world", "title": "Question: x", "defer_reason": "human_blocked: waiting",
         "participants": ["agent", "user"]}
    g.update(extra)
    return g


@pytest.fixture()
def env(monkeypatch):
    monkeypatch.setenv("MIND_AGENT", "echo")


def install(monkeypatch, goals):
    fake = FakeScripts(goals)
    monkeypatch.setattr(pqc, "_sh", fake)
    return fake


def _writer(tmp_path):
    root = tmp_path / "w"
    root.mkdir()
    return AddSandbox(root)


def close(**kw):
    args = dict(qid=QID, answered_by="omni", rationale="keep the old name",
                dry_run=False, amend=False)
    args.update(kw)
    return pqc.close_goal(args["qid"], args["answered_by"], args["rationale"],
                          args["dry_run"], args["amend"])


# --- 1. the close ------------------------------------------------------------

def test_closes_an_open_goal_in_order_and_reads_it_back(env, monkeypatch):
    fake = install(monkeypatch, [goal()])
    res, code = close()
    assert code == 0, res
    assert (res["action"], res["status"], res["verified"], res["goal_id"]) == (
        "closed", "completed", True, "g-100-42")
    assert [c[0] for c in fake.calls] == [
        "aspirations-query.sh", "goal-field-append.sh", "aspirations-complete-by.sh",
        "aspirations-query.sh"]
    g = fake.goals["g-100-42"]
    assert g["status"] == "completed"
    lines = g["outcome_note"].splitlines()
    assert lines[0].startswith("CLOSED by omni at ") and lines[0].endswith(": keep the old name")
    assert lines[-1] == "[appended:pq-close-pq-x]"


def test_complete_by_gets_the_real_agent_and_the_answerer_rides_in_the_note(env, monkeypatch):
    fake = install(monkeypatch, [goal()])
    res, code = close(answered_by="user (owner)")
    assert code == 0, res
    complete = [c for c in fake.calls if c[0] == "aspirations-complete-by.sh"][0]
    assert complete[1] == ["g-100-42", "echo", "--source", "world"]
    assert fake.goals["g-100-42"]["completed_by"] == "echo"
    assert "CLOSED by user (owner) at" in fake.goals["g-100-42"]["outcome_note"]


def test_the_rationale_is_one_line(env, monkeypatch):
    fake = install(monkeypatch, [goal()])
    close(rationale="line one\n  line   two\n")
    assert fake.goals["g-100-42"]["outcome_note"].splitlines()[0].endswith(": line one line two")


def test_no_rationale_means_no_colon_clause(env, monkeypatch):
    fake = install(monkeypatch, [goal()])
    close(rationale="  ")
    first = fake.goals["g-100-42"]["outcome_note"].splitlines()[0]
    assert first.startswith("CLOSED by omni at ") and ": " not in first


def test_an_existing_note_is_kept_not_replaced(env, monkeypatch):
    fake = install(monkeypatch, [goal(outcome_note="earlier remark")])
    close()
    assert fake.goals["g-100-42"]["outcome_note"].startswith("earlier remark\nCLOSED by omni")


def test_the_goal_source_is_forwarded(env, monkeypatch):
    fake = install(monkeypatch, [goal(source="agent")])
    close()
    assert [c for c in fake.calls if c[0] == "goal-field-append.sh"][0][1][:2] == ["--source", "agent"]
    assert [c for c in fake.calls if c[0] == "aspirations-complete-by.sh"][0][1][-1] == "agent"


def test_an_open_duplicate_is_preferred_over_a_terminal_one(env, monkeypatch):
    install(monkeypatch, [goal(status="skipped", gid="g-100-40"), goal(gid="g-100-41")])
    res, code = close()
    assert (code, res["goal_id"]) == (0, "g-100-41")


# --- 2. idempotence ----------------------------------------------------------

@pytest.mark.parametrize("status", ["completed", "skipped", "expired", "superseded",
                                    "decomposed", "archived"])
def test_a_terminal_goal_is_already_terminal_and_nothing_is_written(env, monkeypatch, status):
    fake = install(monkeypatch, [goal(status=status)])
    res, code = close()
    assert (code, res["action"], res["status"]) == (0, "already_terminal", status)
    assert fake.writes() == []


def test_a_retry_after_a_failed_complete_leaves_one_closing_line(env, monkeypatch):
    fake = install(monkeypatch, [goal()])
    fake.complete_fail = True
    res, code = close()
    assert (code, res["action"], res["step"]) == (5, "write_failed", "complete")
    fake.complete_fail = False
    res, code = close()
    assert code == 0 and res["verified"] is True
    note = fake.goals["g-100-42"]["outcome_note"]
    assert note.count("CLOSED by") == 1 and note.count("[appended:pq-close-pq-x]") == 1


# --- 3. fail closed / not found ----------------------------------------------

def test_no_goal_is_not_found_exit_3_and_nothing_is_written(env, monkeypatch):
    fake = install(monkeypatch, [goal(origin_signal="pending_question:someone-else")])
    res, code = close()
    assert (code, res["action"], res["store"]) == (3, "not_found", "goal")
    assert fake.writes() == []
    # the message says where a legacy entry goes and that this script no longer edits the file
    assert ORIGIN in res["error"] and "pending-questions-migrate.sh --apply" in res["error"]
    assert "no longer edits" in res["error"]


@pytest.mark.parametrize("mode", ["rc", "nonjson", "notlist"])
def test_an_unreadable_goal_store_fails_closed(env, monkeypatch, mode):
    fake = install(monkeypatch, [goal()])
    if mode == "rc":
        fake.query_fail = "daemon down"
    else:
        fake.query_raw = "not json" if mode == "nonjson" else '{"error": "x"}'
    res, code = close()
    assert (code, res["action"]) == (4, "goal_store_unreadable")
    assert fake.writes() == []


def test_main_exits_4_not_3_when_the_goal_store_is_unreadable(env, monkeypatch, capsys):
    fake = install(monkeypatch, [goal()])
    fake.query_fail = "daemon down"
    monkeypatch.setattr(sys, "argv", ["x", "--agent", "echo", "--id", QID, "--answered-by", "omni"])
    with pytest.raises(SystemExit) as e:
        pqc.main()
    assert e.value.code == 4
    assert json.loads(capsys.readouterr().out)["action"] == "goal_store_unreadable"


def test_main_exits_3_when_no_goal_carries_the_id_and_needs_no_agent_flag(env, monkeypatch, capsys):
    fake = install(monkeypatch, [])
    monkeypatch.setattr(sys, "argv", ["x", "--id", QID, "--answered-by", "omni"])
    with pytest.raises(SystemExit) as e:
        pqc.main()
    assert e.value.code == 3
    assert json.loads(capsys.readouterr().out)["action"] == "not_found"
    assert fake.writes() == []


def test_the_yaml_test_hook_is_gone(env, monkeypatch, tmp_path):
    """--pq-path named a YAML file and skipped the goal lookup (u7b-2 removed it). With no YAML
    branch it is an unknown option, and the closer drives no script."""
    fake = install(monkeypatch, [goal()])
    monkeypatch.setattr(sys, "argv", ["x", "--pq-path", str(tmp_path / "q.yaml"), "--id", QID,
                                      "--answered-by", "omni"])
    with pytest.raises(SystemExit) as e:
        pqc.main()
    assert e.value.code == 2
    assert fake.calls == []


# --- 4. verification ---------------------------------------------------------

def test_a_complete_that_changed_nothing_is_exit_5_not_a_success(env, monkeypatch):
    fake = install(monkeypatch, [goal()])
    fake.complete_noop = True
    res, code = close()
    assert (code, res["action"], res["verified"]) == (5, "closed", False)


def test_a_failed_append_stops_before_completing(env, monkeypatch):
    fake = install(monkeypatch, [goal()])
    fake.append_fail = True
    res, code = close()
    assert (code, res["action"], res["step"]) == (5, "write_failed", "outcome_note")
    assert [c[0] for c in fake.writes()] == ["goal-field-append.sh"]


# --- 5. dry-run, amend, agent ------------------------------------------------

def test_dry_run_writes_nothing_and_reports_the_note_and_pre_image(env, monkeypatch):
    fake = install(monkeypatch, [goal(outcome_note="earlier")])
    res, code = close(dry_run=True)
    assert (code, res["action"], res["dry_run"]) == (0, "would_close", True)
    assert res["note"].startswith("CLOSED by omni at ")
    assert res["pre_image"]["outcome_note"] == "earlier"
    assert fake.writes() == []


def test_amend_is_refused_on_a_terminal_goal(env, monkeypatch):
    fake = install(monkeypatch, [goal(status="completed")])
    res, code = close(amend=True)
    assert (code, res["action"]) == (2, "amend_unsupported_on_goal")
    assert "decisions channel" in res["error"]
    assert fake.writes() == []


def test_amend_on_an_open_goal_just_closes_it(env, monkeypatch):
    install(monkeypatch, [goal()])
    res, code = close(amend=True)
    assert (code, res["action"]) == (0, "closed")


def test_no_bound_agent_is_refused_before_any_write(monkeypatch):
    monkeypatch.delenv("MIND_AGENT", raising=False)
    fake = install(monkeypatch, [goal()])
    res, code = close()
    assert (code, res["action"]) == (2, "no_agent")
    assert fake.writes() == []


# --- 6. the writer/reader pair -----------------------------------------------

def test_the_line_it_writes_is_the_line_the_reader_parses(env, monkeypatch, tmp_path):
    writer = _writer(tmp_path)
    body = filed_body(writer, QID)
    fake = install(monkeypatch, [dict(goal(), description=body["description"])])
    close(answered_by="omni", rationale="yes: keep it")
    closed = fake.goals["g-100-42"]
    rd = Reader(tmp_path / "r")
    rd.set_goals([record(body, "g-100-42", status="completed", outcome_note=closed["outcome_note"],
                         completed_by=closed["completed_by"], completed_at=closed["completed_at"])])
    rc, out, err = rd.run()
    assert rc == 0, err
    e = out[0]
    assert (e["status"], e["answered_by"], e["answer"]) == ("resolved", "omni", "yes: keep it")


# --- 7. the real endpoints ---------------------------------------------------

def _call(port, method, path, body=None, agent="alpha"):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                 data=None if body is None else json.dumps(body).encode("utf-8"),
                                 method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", agent)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def test_real_endpoints_accept_note_then_complete_on_a_question_goal(tmp_path, monkeypatch):
    from _daemon_fixture import DaemonFixture

    monkeypatch.setenv("MIND_API_TOKEN", "")  # the in-process daemon reads this per request
    body = filed_body(_writer(tmp_path), QID)
    tmp = tmp_path / "ep"
    tmp.mkdir()
    world = _make_world(tmp)
    with DaemonFixture(world) as df:
        status, out = _call(df.port, "POST", "/v1/aspirations/add-goal?asp_id=asp-100&source=world", body)
        assert status == 200, out[:400]
        gid = json.loads(out)["goal_id"]
        note = "CLOSED by omni at 2026-10-24T16:40:00: keep the old name"
        status, out = _call(df.port, "POST",
                            f"/v1/aspirations/update-goal?id={gid}&field=outcome_note&source=world",
                            note)
        assert status == 200, f"note write refused: {status} {out[:400]}"
        status, out = _call(df.port, "POST",
                            f"/v1/aspirations/complete-by?goal_id={gid}&source=world&agent_name=echo")
        assert status == 200, f"completion refused: {status} {out[:400]}"
        stored = _find_goal(world, gid)
        assert stored is not None
        assert stored["status"] == "completed" and stored["completed_by"] == "echo"
        assert stored["outcome_note"] == note
        assert stored["origin_signal"] == ORIGIN
