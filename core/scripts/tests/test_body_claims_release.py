"""Tests for core/scripts/body-claims-release.py (worker /stop release step).

The I/O legs are injected, so every verdict branch runs without a daemon.
The invariant that matters most is the error branch: a claim query that could
not run must never read as "nothing held", because that is the answer that
ends the stop's release check with claims still locked.
"""
import importlib.util
import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

_spec = importlib.util.spec_from_file_location(
    "body_claims_release_ut", SCRIPTS / "body-claims-release.py")
bcr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bcr)

AGENT = "agent-a"
SID = "0123456789abcdef0123456789abcdef"


class Fakes:
    """Scripted I/O: `claims` is consumed one list per query call. `board` is
    the board slot's verdict; `calls` records the order the legs ran in."""

    def __init__(self, claims, row_after=None, query_error_on=None,
                 board=None, posted=True, release_rc=0):
        self.claims = list(claims)
        self.row_after = row_after
        self.query_error_on = query_error_on
        self.board = board or {"verdict": "no-slot"}
        self.posted = posted
        self.release_rc = release_rc
        self.query_calls = 0
        self.released = []
        self.announced = []
        self.noted = []
        self.standing_dry = []
        self.calls = []
        self.cleared = 0

    def query(self, agent, sid):
        self.calls.append("query")
        self.query_calls += 1
        if self.query_error_on == self.query_calls:
            raise bcr.QueryError("daemon unreachable")
        return self.claims.pop(0) if self.claims else []

    def release(self, agent, sid, goal_id, source):
        self.calls.append("release")
        self.released.append((goal_id, source))
        return {"goal_id": goal_id, "source": source, "rc": self.release_rc}

    def announce(self, agent, sid, goal_id):
        self.calls.append("announce")
        self.announced.append(goal_id)
        if self.posted:
            return {"goal_id": goal_id, "posted": True, "id": "msg-1"}
        return {"goal_id": goal_id, "posted": False, "error": "daemon HTTP 500"}

    def note(self, agent, sid, goal_id, source, run):
        self.calls.append("note")
        self.noted.append((goal_id, source, run["post"]))
        return {"goal_id": goal_id, "post": run["post"], "rc": 0}

    def standing(self, agent, sid, dry_run=False):
        self.calls.append("standing")
        self.standing_dry.append(dry_run)
        return dict(self.board)

    def clear(self, agent, sid):
        self.calls.append("clear")
        self.cleared += 1
        return {"verdict": "absent", "body_row": "cleared"}

    def read_row(self, agent, sid):
        return self.row_after

    def run(self, **kw):
        return bcr.release_all(AGENT, SID, query=self.query, release=self.release,
                               clear=self.clear, read_row=self.read_row,
                               announce=self.announce, standing=self.standing,
                               note=self.note, **kw)


def _goal(gid, source="world", status="pending"):
    return {"goal_id": gid, "source": source, "status": status, "title": "t"}


def test_nothing_held_still_clears_rows():
    # The cc-15 case: the goal is already terminal, so there is no claim to
    # release, but the body row still reads busy. The clear must still run.
    f = Fakes([[], []])
    out = f.run()
    assert out["verdict"] == "nothing-held"
    assert f.released == []
    assert f.cleared == 1
    assert bcr.EXIT[out["verdict"]] == 0


def test_releases_each_claim_on_its_own_queue():
    f = Fakes([[_goal("g-1-01"), _goal("g-2-02", source="agent", status="in-progress")], []])
    out = f.run()
    assert out["verdict"] == "released"
    assert f.released == [("g-1-01", "world"), ("g-2-02", "agent")]
    assert bcr.EXIT[out["verdict"]] == 0


def test_claim_surviving_release_is_residue():
    f = Fakes([[_goal("g-1-01")], [_goal("g-1-01")]])
    out = f.run()
    assert out["verdict"] == "residue"
    assert out["still_claimed"] == ["g-1-01"]
    assert bcr.EXIT[out["verdict"]] == 1


def test_body_row_surviving_clear_is_residue():
    row = {"goal_id": "g-9-09", "phase": "4"}
    f = Fakes([[], []], row_after=row)
    out = f.run()
    assert out["verdict"] == "residue"
    assert out["body_row"] == row


def test_unreadable_query_is_error_never_nothing_held():
    f = Fakes([[]], query_error_on=1)
    out = f.run()
    assert out["verdict"] == "error"
    assert out["stage"] == "query"
    assert f.released == [] and f.cleared == 0
    assert bcr.EXIT[out["verdict"]] == 2


def test_unreadable_read_back_is_error_not_released():
    f = Fakes([[_goal("g-1-01")]], query_error_on=2)
    out = f.run()
    assert out["verdict"] == "error"
    assert out["stage"] == "read-back"
    assert f.released == [("g-1-01", "world")]


def test_dry_run_changes_nothing():
    f = Fakes([[_goal("g-1-01")]])
    out = f.run(dry_run=True)
    assert out["verdict"] == "dry-run"
    assert out["would_release"][0]["goal_id"] == "g-1-01"
    assert f.released == [] and f.cleared == 0 and f.announced == []
    assert f.standing_dry == [True], "the board slot must get --dry-run too"


def test_empty_sid_refused_before_any_io(capsys):
    assert bcr.main(["--agent", AGENT, "--sid", "  "]) == 2
    assert json.loads(capsys.readouterr().out)["verdict"] == "error"


class _Proc:
    def __init__(self, stdout, rc=0, stderr=""):
        self.stdout, self.returncode, self.stderr = stdout, rc, stderr


def test_query_normalizes_rows(monkeypatch):
    rows = [{"id": "g-1-01", "source": "world", "status": "pending", "title": "a"},
            {"goal_id": "g-2-02", "source": "agent", "status": "blocked"},
            "not-a-row"]
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _Proc(json.dumps(rows)))
    held = bcr.query_claims(AGENT, SID)
    assert [(h["goal_id"], h["source"]) for h in held] == [("g-1-01", "world"),
                                                          ("g-2-02", "agent")]


@pytest.mark.parametrize("proc", [
    _Proc("", rc=1, stderr="no daemon"),
    _Proc("not json"),
    _Proc(json.dumps({"error": "filter required"})),
])
def test_query_failure_shapes_raise(monkeypatch, proc):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: proc)
    with pytest.raises(bcr.QueryError):
        bcr.query_claims(AGENT, SID)


def test_body_row_read_null_is_absent_and_failure_raises(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _Proc("null"))
    assert bcr.read_body_row(AGENT, SID) is None
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _Proc("", rc=3, stderr="x"))
    with pytest.raises(bcr.QueryError):
        bcr.read_body_row(AGENT, SID)


# ── The board leg and the release announcements () ────────────────


def test_board_leg_runs_before_the_claim_query():
    f = Fakes([[_goal("g-1-01")], []])
    f.run()
    assert f.calls[0] == "standing", f.calls


def test_world_release_is_announced_agent_and_terminal_ones_are_not():
    f = Fakes([[_goal("g-1-01"), _goal("g-2-02", source="agent"),
                _goal("g-3-03", status="completed")], []])
    out = f.run()
    assert out["verdict"] == "released"
    assert f.announced == ["g-1-01"]
    assert [a["goal_id"] for a in out["announced"]] == ["g-1-01"]


def test_failed_release_is_not_announced():
    f = Fakes([[_goal("g-1-01")], [_goal("g-1-01")]], release_rc=1)
    out = f.run()
    assert f.announced == []
    assert out["verdict"] == "residue"


def test_release_whose_post_failed_is_residue():
    f = Fakes([[_goal("g-1-01")], []], posted=False)
    out = f.run()
    assert out["verdict"] == "residue"
    assert out["unannounced"] == ["g-1-01"]
    assert out["still_claimed"] == [] and out["body_row"] is None
    assert bcr.EXIT[out["verdict"]] == 1


@pytest.mark.parametrize("board,verdict", [
    ({"verdict": "no-slot"}, "nothing-held"),
    ({"verdict": "nothing-held", "residue": []}, "nothing-held"),
    ({"verdict": "released", "posted": ["msg-1"]}, "released"),
    ({"verdict": "residue", "residue": [{"kind": "run"}]}, "residue"),
    # A slot that could not answer may still hold something: never clean.
    ({"verdict": "error", "stage": "read"}, "residue"),
])
def test_board_verdict_folds_into_the_stop_verdict(board, verdict):
    f = Fakes([[], []], board=board)
    out = f.run()
    assert out["verdict"] == verdict
    assert out["standing"] == board


def test_board_verdict_rides_along_when_the_claim_query_fails():
    f = Fakes([[]], query_error_on=1, board={"verdict": "released"})
    out = f.run()
    assert out["verdict"] == "error" and out["standing"]["verdict"] == "released"


@pytest.mark.parametrize("board,verdict", [
    ({"verdict": "no-slot"}, "nothing-held"),
    ({"verdict": "nothing-held"}, "nothing-held"),
    ({"verdict": "released"}, "released"),
    ({"verdict": "dry-run"}, "dry-run"),
    ({"verdict": "residue"}, "residue"),
    ({"verdict": "error"}, "error"),
    ({"verdict": "something-new"}, "error"),
])
def test_standing_only_runs_the_board_leg_alone(board, verdict):
    f = Fakes([[_goal("g-1-01")]], board=board)
    out = f.run(standing_only=True)
    assert out["verdict"] == verdict
    assert f.calls == ["standing"], "a park keeps its claims: no claim leg may run"
    assert bcr.EXIT[out["verdict"]] == {"nothing-held": 0, "released": 0, "dry-run": 0,
                                        "residue": 1, "error": 2}[verdict]


# ── A run the session leaves open () ──────────────────────────────


def _runs(*pairs):
    return {"verdict": "residue",
            "open_runs": [{"goal": g, "post": p, "why": "started, no end"} for g, p in pairs]}


def test_an_open_run_is_noted_on_its_goal_before_the_claim_goes():
    """The next holder reads the record, and only this session knows what it started."""
    f = Fakes([[_goal("g-1-01"), _goal("g-2-02", source="agent"),
                _goal("g-3-03", status="completed")], []],
              board=_runs(("g-1-01", "msg-a"), ("g-9-09", "msg-b"), ("g-3-03", "msg-c"),
                          ("g-2-02", "msg-d"), ("g-1-01", "msg-e")))
    out = f.run()
    assert f.noted == [("g-1-01", "world", "msg-a"), ("g-2-02", "agent", "msg-d"),
                       ("g-1-01", "world", "msg-e")], "held, unfinished goals only"
    assert out["run_notes"] == [{"goal_id": g, "post": p, "rc": 0} for g, _, p in f.noted]
    assert "note" not in f.calls[f.calls.index("release"):], f.calls


def test_the_notes_are_named_when_the_read_back_fails():
    f = Fakes([[_goal("g-1-01")]], query_error_on=2, board=_runs(("g-1-01", "msg-a")))
    out = f.run()
    assert out["stage"] == "read-back" and [n["post"] for n in out["run_notes"]] == ["msg-a"]


@pytest.mark.parametrize("kw", [{"dry_run": True}, {"standing_only": True}])
def test_a_question_or_a_park_writes_no_note(kw):
    f = Fakes([[_goal("g-1-01")], []], board=_runs(("g-1-01", "msg-a")))
    out = f.run(**kw)
    assert f.noted == [] and "run_notes" not in out
    assert out["standing"]["open_runs"], "the caller still reads which run is open"


def test_the_line_names_the_run_and_a_failed_write_is_reported(monkeypatch):
    seen = {}

    def run(argv, **kw):
        seen.update(argv=argv, env=kw["env"])
        return _Proc("", rc=seen.get("rc", 0), stderr="could not lock the store\n")
    monkeypatch.setattr(subprocess, "run", run)
    row = {"goal": "g-1-01", "post": "msg-a", "why": "started, no end"}
    assert bcr.note_open_run(AGENT, SID, "g-1-01", "agent", row) == {
        "goal_id": "g-1-01", "post": "msg-a", "rc": 0}
    assert seen["argv"][-6:-1] == ["--source", "agent", "g-1-01", "progress_note", "open-run-msg-a"]
    assert seen["argv"][-7].endswith("goal-field-append.sh")
    assert "msg-a (started, no end)" in seen["argv"][-1]
    assert seen["argv"][-1].endswith("Next holder: end that run first.")
    assert SID not in seen["argv"][-1] and seen["env"]["MIND_SID"] == SID
    seen["rc"] = 1
    out = bcr.note_open_run(AGENT, SID, "g-1-01", "world", {"post": None})
    assert out["rc"] == 1 and "could not lock" in out["stderr"] and out["post"] == "unnamed"


class _Rt:
    def __init__(self, reply='{"ok": true, "id": "msg-20261214-150000-agent-a-1"}', exc=None):
        self.reply, self.exc, self.calls = reply, exc, []

    def rt_call(self, method, path, query=None, body=None, headers=None):
        self.calls.append({"method": method, "path": path, "query": dict(query or {}),
                           "body": body, "headers": dict(headers or {})})
        if self.exc:
            raise self.exc
        return self.reply


def test_announce_posts_a_typed_release_scoped_to_this_session():
    rt = _Rt()
    out = bcr.announce_release(AGENT, SID, "g-1-01", rt=rt)
    assert out == {"goal_id": "g-1-01", "posted": True,
                   "id": "msg-20261214-150000-agent-a-1"}
    (c,) = rt.calls
    assert (c["method"], c["path"]) == ("POST", "/v1/board/post")
    assert c["query"]["channel"] == "coordination" and c["query"]["type"] == "release"
    assert c["query"]["author"] == AGENT
    assert "g-1-01" in c["query"]["tags"].split(",")
    assert c["headers"]["X-Mind-Sid"] == SID     # guard-7726: this session, explicitly
    assert c["body"].startswith("RELEASING g-1-01 ")
    # The stranded-claim sweep's signature widens the consumer's pairing to every
    # session of the agent; a Body's own release must clear only its own claim.
    assert "sweep running as" not in c["body"]


@pytest.mark.parametrize("rt", [
    _Rt(reply='{"ok": true}'),
    _Rt(reply="not json"),
    _Rt(exc=RuntimeError("daemon HTTP 503")),
])
def test_announce_failure_is_reported_never_swallowed(rt):
    out = bcr.announce_release(AGENT, SID, "g-1-01", rt=rt)
    assert out["posted"] is False and out["error"]


def _slot(tmp_path, body):
    d = tmp_path / "scripts"
    d.mkdir(parents=True, exist_ok=True)
    (d / "body-standing-release.py").write_text(body, encoding="utf-8")
    return tmp_path


def test_slot_verdict_is_its_last_json_line(tmp_path, monkeypatch):
    world = _slot(tmp_path, "import json, sys\nprint('reading the board')\n"
                            "print(json.dumps({'verdict': 'released', 'argv': sys.argv[1:]}))\n")
    monkeypatch.setattr(bcr, "WORLD_DIR", world)
    out = bcr.release_standing(AGENT, SID, dry_run=True)
    assert out["verdict"] == "released" and out["rc"] == 0
    assert out["argv"] == ["--agent", AGENT, "--sid", SID, "--dry-run"]


def test_slot_runs_with_this_sid_not_the_inherited_one(tmp_path, monkeypatch):
    world = _slot(tmp_path, "import json, os\nprint(json.dumps({'verdict': 'nothing-held', "
                            "'sid': os.environ.get('MIND_SID'), 'agent': os.environ.get('MIND_AGENT')}))\n")
    monkeypatch.setattr(bcr, "WORLD_DIR", world)
    monkeypatch.setenv("MIND_SID", "another-session")
    out = bcr.release_standing(AGENT, SID)
    assert (out["sid"], out["agent"]) == (SID, AGENT)


def test_world_with_no_slot_is_a_designed_no_op(tmp_path, monkeypatch):
    monkeypatch.setattr(bcr, "WORLD_DIR", tmp_path)
    assert bcr.release_standing(AGENT, SID) == {"verdict": "no-slot"}


def test_unresolved_world_is_an_error_never_no_slot(monkeypatch):
    # guard-2822: "could not look" must not share an encoding with "nothing here".
    monkeypatch.setattr(bcr, "WORLD_DIR", None)
    out = bcr.release_standing(AGENT, SID)
    assert out["verdict"] == "error" and out["stage"] == "slot"


@pytest.mark.parametrize("body", [
    "print('not json')\n",
    "import json\nprint(json.dumps({'verdict': 'maybe'}))\n",
    "import json\nprint(json.dumps(['released']))\n",
    "import sys\nsys.exit(3)\n",
])
def test_unreadable_slot_answer_is_an_error(tmp_path, monkeypatch, body):
    monkeypatch.setattr(bcr, "WORLD_DIR", _slot(tmp_path, body))
    out = bcr.release_standing(AGENT, SID)
    assert out["verdict"] == "error" and out["stage"] == "unparseable"


def test_slot_that_never_answers_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(bcr, "WORLD_DIR", _slot(tmp_path, "import time\ntime.sleep(30)\n"))
    monkeypatch.setattr(bcr, "STANDING_TIMEOUT_S", 1)
    out = bcr.release_standing(AGENT, SID)
    assert out["verdict"] == "error" and out["stage"] == "timeout"


def _stub_release_all(monkeypatch):
    seen = {}

    def fake(agent, sid, dry_run=False, standing_only=False):
        seen.update(agent=agent, sid=sid, dry_run=dry_run, standing_only=standing_only)
        return {"verdict": "nothing-held"}
    monkeypatch.setattr(bcr, "release_all", fake)
    return seen


def test_main_passes_standing_only(monkeypatch):
    seen = _stub_release_all(monkeypatch)
    assert bcr.main(["--agent", AGENT, "--sid", SID, "--standing-only"]) == 0
    assert seen["standing_only"] is True and seen["dry_run"] is False


@pytest.mark.parametrize("rel", [
    "core/config/conventions/worker-loop-rare-branches.md",
    ".claude/skills/aspirations-graceful-stop/SKILL.md",
])
def test_park_and_graceful_stop_run_the_board_leg_as_written(rel, monkeypatch):
    """guard-920 + guard-1943: the CALL SITE, run through the real parser."""
    text = (REPO / rel).read_text(encoding="utf-8")
    lines = [ln for ln in text.splitlines()
             if "body-claims-release.py" in ln and "--sid" in ln]
    assert lines, f"{rel} no longer runs body-claims-release.py"
    cmd = lines[0][lines[0].index("py -3"):].split("||")[0]
    argv = shlex.split(cmd)[3:]                  # drop `py -3 <script>`
    argv = [{"$MIND_SID": SID, "$MIND_AGENT": AGENT, "<agent>": AGENT}.get(a, a)
            for a in argv]
    seen = _stub_release_all(monkeypatch)
    monkeypatch.setattr("body_manners.body_present", lambda root=None: False)   # --run-end changes nothing here
    assert bcr.main(argv) == 0, f"{rel}: the call as written is refused: {argv}"
    assert seen == {"agent": AGENT, "sid": SID, "dry_run": False, "standing_only": True}


def _section(text, start, end):
    a = text.index(start)
    return text[a:text.index(end, a)]


def test_chat_stop_gives_back_this_sessions_claims_before_the_tidy_up(monkeypatch):
    """guard-8062: /stop's IDLE branch (an assistant chat session) releases what the session
    holds. Until 2026-12-17 only the worker path did, so a chat seat kept its claim through a
    stop and the goal stayed out of every queue."""
    text = (REPO / ".claude/skills/stop/SKILL.md").read_text(encoding="utf-8")
    idle = _section(text, "### IDLE (assistant or reader mode)", "### UNINITIALIZED")
    lines = [ln for ln in idle.splitlines()
             if "body-claims-release.py" in ln and "--sid" in ln]
    assert lines, "the IDLE branch of /stop no longer runs body-claims-release.py"
    tidy = idle.index("stop-closeout.sh --agent <agent-name> --path chat")
    assert idle.index(lines[0]) < tidy, "the release must come before the tidy-up, which ends the reply"
    cmd = lines[0][lines[0].index("py -3"):].split("||")[0]
    argv = shlex.split(cmd)[3:]                  # drop `py -3 <script>`
    argv = [{"$MIND_SID": SID, "<agent-name>": AGENT}.get(a, a) for a in argv]
    seen = _stub_release_all(monkeypatch)
    assert bcr.main(argv) == 0, f"the call as written is refused: {argv}"
    assert seen == {"agent": AGENT, "sid": SID, "dry_run": False, "standing_only": False}


def test_assistant_contract_names_the_release():
    """The contract a chat session is handed again after every compaction carries the rule."""
    text = (REPO / "core/config/modes/assistant.md").read_text(encoding="utf-8")
    rules = text[text.index("## Interaction Rules"):]
    assert "body-claims-release.py" in rules and "BEFORE the reply" in rules



# --- --run-end: a home gives back its goal claims when its run ends () ------------------------------

RUN_END = ["--agent", AGENT, "--sid", SID, "--standing-only", "--run-end"]


@pytest.mark.parametrize("home,standing_only", [(True, False), (False, True)])
def test_run_end_is_the_full_release_only_in_a_home(monkeypatch, tmp_path, home, standing_only):
    """A real workspace, so the run end is seen to ask about the workspace and not about the scripts folder."""
    seen = _stub_release_all(monkeypatch)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    if home:
        (tmp_path / "bin").mkdir()
        (tmp_path / "bin" / "body.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr("body_manners.project_root", lambda: workspace)
    assert bcr.main(RUN_END) == 0
    assert seen == {"agent": AGENT, "sid": SID, "dry_run": False, "standing_only": standing_only}


def test_a_park_in_a_home_keeps_its_claims(monkeypatch):
    """--standing-only alone (a park, a failed turn) never releases a goal, home or not."""
    seen = _stub_release_all(monkeypatch)
    monkeypatch.setattr("body_manners.body_present", lambda root=None: True)
    assert bcr.main(RUN_END[:-1]) == 0
    assert seen["standing_only"] is True


def test_the_graceful_stop_says_that_the_run_ends():
    text = (REPO / ".claude/skills/aspirations-graceful-stop/SKILL.md").read_text(encoding="utf-8")
    line = next(ln for ln in text.splitlines() if "body-claims-release.py" in ln and "--sid" in ln)
    assert "--standing-only --run-end" in line


OTHER_SID = "fedcba9876543210fedcba9876543210"


@pytest.mark.parametrize("home", [True, False])
def test_run_end_end_to_end_frees_own_claim_and_no_other_sessions(monkeypatch, tmp_path, home):
    """Home G's record, through the real wrappers and a fixture daemon. The other claim belongs to another
    session of the SAME agent and must stay untouched; on a fleet agent both stay."""
    from _daemon_fixture import DaemonFixture, aged_claim_stamp
    stamp = aged_claim_stamp()

    def goal(gid, sid):
        return {"id": gid, "title": "Keep learning", "description": "t", "status": "in-progress",
                "priority": "HIGH", "recurring": True, "interval_hours": 0.2, "blocked_by": [],
                "participants": ["agent"], "claimed_by": "alpha", "claimed_by_sid": sid, "claimed_at": stamp,
                "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
                "origin_signal": "user_directive"}

    world, agent_dir = tmp_path / "world", tmp_path / "alpha"
    world.mkdir()
    (agent_dir / "session").mkdir(parents=True)
    asp = {"id": "asp-9917", "title": "t", "motivation": "t", "scope": "project", "priority": "HIGH",
           "status": "active", "created": "2026-12-23T11:00:00",
           "goals": [goal("g-9917-01", SID), goal("g-9917-02", OTHER_SID)]}
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    for name in ("aspirations.jsonl", "aspirations-archive.jsonl"):
        (agent_dir / name).write_text("", encoding="utf-8")
    monkeypatch.setattr("body_manners.body_present", lambda root=None: home)
    monkeypatch.setattr(bcr, "WORLD_DIR", world)
    monkeypatch.setenv("MIND_AGENT_DIR", str(agent_dir))
    with DaemonFixture(world):
        rc = bcr.main(["--agent", "alpha", "--sid", SID, "--standing-only", "--run-end"])
        rec = json.loads((world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines()[0])
    own, other = rec["goals"]
    assert rc == 0
    if home:
        assert own["status"] == "pending" and not own.get("claimed_by") and not own.get("claimed_by_sid")
    else:
        assert (own["status"], own["claimed_by_sid"]) == ("in-progress", SID)
    assert (other["status"], other["claimed_by"], other["claimed_by_sid"], other["claimed_at"]) == (
        "in-progress", "alpha", OTHER_SID, stamp)
