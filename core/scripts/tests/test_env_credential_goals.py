"""env-credential-goals: /boot Phase -0.5 in one command.

check() takes the run function and a project root, so no test reads the live
store or the repo's own .env files.
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

import _paths  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "env-credential-goals.py"
CMD_SH = SCRIPTS / "env-credential-goals.sh"
SKILL = REPO / ".claude" / "skills" / "boot" / "SKILL.md"

spec = importlib.util.spec_from_file_location("env_credential_goals", CMD_PY)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


@pytest.fixture(autouse=True)
def queues(tmp_path, monkeypatch):
    """The world and agent queues are a fixture (both empty), never the box's live ones."""
    for name in ("WORLD_DIR", "AGENT_DIR"):
        (tmp_path / name).mkdir()
        monkeypatch.setattr(_paths, name, tmp_path / name)


class Store:
    source = "world"

    def __init__(self, status, missing, goals=None, fail=None):
        self.status, self.missing, self.goals, self.fail = status, missing, goals or {}, fail
        self.filed = []
        self.updated = []

    def __call__(self, script, *args, stdin=None):
        if self.fail and self.fail in (script,) + args:
            raise m.CallFailed("boom")
        if script == "env-read.sh":
            return self.status if args[0] == "status" else self.missing
        if script == "aspirations-query.sh":
            assert args[2:] == ("--goal-status", m.OPEN_STATUSES)
            return self.goals.get((args[0], args[1]), [])
        if script == "aspirations-add-goal.sh":
            assert args[:2] == ("--source", self.source)
            self.filed.append((args[2], json.loads(stdin)))
            return {"id": "g-9-%d" % len(self.filed)}
        if script == "aspirations-update-goal.sh":
            self.updated.append(args)
            return {"id": args[0], "status": args[2]}
        raise AssertionError(script)


class CleanupStore:
    """A store holding open goals; a skipped goal leaves the open set (idempotence).
    The query endpoint filters by title substring, as the real one does — a goal of
    another origin never matches the cleanup's query."""

    def __init__(self, open_goals):
        self.open_goals = list(open_goals)  # [{"goal_id": ..., "title": ...}, ...]
        self.skipped = []
        self.updates = []
        self.fail = None

    def __call__(self, script, *args, stdin=None):
        if self.fail and self.fail in (script,) + args:
            raise m.CallFailed("boom")
        if script == "aspirations-query.sh":
            assert args[:4] == ("--title-contains", "to .env.local",
                                "--goal-status", m.OPEN_STATUSES)
            return [g for g in self.open_goals if args[1] in g["title"]]
        if script == "aspirations-update-goal.sh":
            gid, field, value = args[:3]
            assert (field, value) == ("status", "skipped")
            self.updates.append(args)
            self.skipped.append(gid)
            self.open_goals = [g for g in self.open_goals if g["goal_id"] != gid]
            return {"id": gid, "status": "skipped"}
        raise AssertionError(script)


def root(tmp_path, example=True, local=True):
    if example:
        (tmp_path / ".env.example").write_text("# A_KEY=\n", encoding="utf-8")
    if local:
        (tmp_path / ".env.local").write_text("A_KEY=x\n", encoding="utf-8")
    return tmp_path


def test_no_example_skips(tmp_path):
    line, rows = m.check(root(tmp_path, example=False), Store([], []))
    assert line == "ENV: skipped (no .env.example)" and rows == []


@pytest.mark.parametrize("home", [True, False])
def test_a_members_home_gets_no_credential_goal(tmp_path, home):
    """The nine placeholders of the exported .env.example became goals for the member of each new
    home (g-374-17956). The body verb beside the workspace is what makes it a home."""
    work = tmp_path / "work"
    work.mkdir()
    if home:
        (tmp_path / "bin").mkdir()
        (tmp_path / "bin" / "body.sh").write_text("", encoding="utf-8")
    store = Store([{"key": "A"}], ["A"])
    line, rows = m.check(root(work), store, apply=True, asp="asp-7")
    if home:
        assert (line, rows, store.filed) == ("ENV: skipped (a member's home)", [], [])
    else:
        assert [r["state"] for r in rows] == ["filed"] and len(store.filed) == 1


def test_all_present_reports_the_count(tmp_path):
    line, rows = m.check(root(tmp_path), Store([{"key": "A"}, {"key": "B"}], []))
    assert line == "ENV: 2 credentials configured" and rows == []


def test_missing_keys_are_checked_against_open_goals(tmp_path):
    store = Store([{"key": "A"}, {"key": "B"}], ["A", "B"],
                  goals={("--description-contains", "B"): [{"goal_id": "g-1-2"}]})
    line, rows = m.check(root(tmp_path), store)
    assert line == "ENV: Missing credentials: A, B"
    assert rows == [{"key": "A", "state": "needs a goal"},
                    {"key": "B", "state": "covered", "goal": "g-1-2"}]
    assert store.filed == []


def test_the_goal_goes_to_the_queue_that_holds_the_aspiration(tmp_path):
    (tmp_path / "AGENT_DIR" / "aspirations.jsonl").write_text(
        '{"id": "asp-7", "title": "t", "status": "active", "goals": []}\n', encoding="utf-8")
    store = Store([{"key": "A"}], ["A"])
    store.source = "agent"
    _line, rows = m.check(root(tmp_path), store, apply=True, asp="asp-7")
    assert rows == [{"key": "A", "state": "filed", "goal": "g-9-1"}]


def test_no_local_file_line_and_apply_files_only_uncovered(tmp_path):
    store = Store([{"key": "A"}, {"key": "B"}], ["A", "B"],
                  goals={("--title-contains", "B"): [{"goal_id": "g-1-2"}]})
    line, rows = m.check(root(tmp_path, local=False), store, apply=True, asp="asp-7")
    assert line.startswith("ENV: No .env.local found")
    assert [r["state"] for r in rows] == ["filed", "covered"]
    asp, body = store.filed[0]
    assert asp == "asp-7" and body["title"] == "Add A to .env.local"
    assert body["participants"] == ["user"] and body["priority"] == "MEDIUM"
    assert body["verification"]["checks"][0]["command"] == "bash core/scripts/env-read.sh has A"
    assert body["origin_signal"] == "detector:env-missing-a"


def test_a_failed_query_leaves_the_key_unfiled(tmp_path):
    store = Store([{"key": "A"}], ["A"], fail="aspirations-query.sh")
    line, rows = m.check(root(tmp_path), store, apply=True, asp="asp-7")
    assert rows[0]["state"] == "unchecked" and store.filed == []


def test_unreadable_env_read(tmp_path):
    line, rows = m.check(root(tmp_path), Store([], [], fail="env-read.sh"))
    assert line.startswith("ENV: unreadable") and rows == []


def test_origin_signal_is_allowed():
    from gates.origin_signal import is_valid
    assert is_valid(m.goal_body("SOME_API_KEY")["origin_signal"])


def test_apply_needs_asp():
    assert m.main(["--apply"]) == 2


def test_wrapper_runs_help():
    proc = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "--asp" in proc.stdout


def test_skill_phase_minus_half_calls_the_command():
    text = SKILL.read_text(encoding="utf-8")
    phase = text[text.index("## Phase -0.5: Environment Check"):text.index("## Step 0:")]
    assert "bash core/scripts/env-credential-goals.sh" in phase
    assert "Bash: env-read.sh status" not in phase


@pytest.mark.parametrize("asp", ["asp-mind-0a1b2c3d4e5f", "g-101-02", "asp-7"])
def test_apply_refuses_an_id_no_goal_can_be_filed_under(monkeypatch, capsys, asp):
    """The add-goal endpoint takes asp-NNN only. A home's own aspiration can have another id, and
    each missing key then cost one refused call (8 in one start, 2026-12-23)."""
    monkeypatch.setattr(m, "check", lambda *a, **k: pytest.fail("no call is made for such an id"))
    assert m.main(["--apply", "--asp", asp]) == 2
    err = capsys.readouterr().err
    assert repr(asp) in err and "asp-NNN" in err


@pytest.mark.parametrize("asp", ["asp-001", "asp-xw-20260717T220413"])
def test_apply_takes_every_id_the_endpoint_takes(monkeypatch, asp):
    seen = []
    monkeypatch.setattr(m, "check", lambda root, apply, asp: (seen.append(asp), ("ENV: ok", []))[1])
    assert m.main(["--apply", "--asp", asp]) == 0 and seen == [asp]


# --- a member's home ( skip;  cleanup) ----------------------------------------------------

def give_body(tmp_path):
    """A member's home: the workspace root sits beside the vessel's body verb
    (<home>/../bin/body.sh is a file). The verb lives in tmp_path/bin, never in
    tmp_path.parent/bin — that dir is shared by every test in the session."""
    home = tmp_path / "home"
    home.mkdir()
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "body.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    return home


def env_goals(prefix="g-1"):
    """The eight open goals the detector filed before v2.12.148."""
    return [{"goal_id": "%s-%d" % (prefix, i + 1), "title": "Add KEY%d to .env.local" % (i + 1)}
            for i in range(8)]


def test_a_members_home_files_nothing_and_skips(tmp_path):
    home = give_body(tmp_path)
    line, rows = m.check(root(home), Store([], ["A"]))
    assert line == "ENV: skipped (a member's home)" and rows == []


def test_a_members_home_read_only_makes_no_store_call(tmp_path):
    home = give_body(tmp_path)
    calls = []

    def spy(script, *args, stdin=None):
        calls.append(script)
        return []

    line, rows = m.check(root(home), spy)
    assert line == "ENV: skipped (a member's home)" and rows == [] and calls == []


def test_a_members_home_skips_the_eight_old_goals_once(tmp_path):
    """One boot sets every open env-missing goal to skipped; the second boot changes nothing."""
    home = give_body(tmp_path)
    store = CleanupStore(env_goals())
    line, rows = m.check(root(home), store, apply=True, asp="asp-7")
    assert line == "ENV: skipped (a member's home)" and rows == []
    assert store.skipped == ["g-1-%d" % i for i in range(1, 9)]
    line, rows = m.check(root(home), store, apply=True, asp="asp-7")  # second boot
    assert line == "ENV: skipped (a member's home)" and store.open_goals == [] and len(store.updates) == 8


def test_a_members_home_cleanup_uses_the_aspirations_queue(tmp_path, monkeypatch):
    home = give_body(tmp_path)
    monkeypatch.setattr(m, "_source_for", lambda asp: "agent")
    store = CleanupStore(env_goals()[:1])
    m.check(root(home), store, apply=True, asp="asp-7")
    assert store.updates[0][:5] == ("g-1-1", "status", "skipped", "--source", "agent")
    assert store.updates[0][5:7] == ("--outcome-note",
                                     "superseded by g-374-17978: a member's home gets no setup goals for a developer")


def test_a_members_home_cleanup_skips_a_goal_in_its_own_queue(tmp_path, monkeypatch):
    """Both queues can hold the same id, and the aspiration the start picked can lie in the other one."""
    home = give_body(tmp_path)
    monkeypatch.setattr(m, "_source_for", lambda asp: "world")
    store = CleanupStore([dict(env_goals()[0], source="agent")])
    m.check(root(home), store, apply=True, asp="asp-7")
    assert store.updates[0][3:5] == ("--source", "agent")


def test_a_members_home_survives_a_failed_cleanup(tmp_path):
    home = give_body(tmp_path)
    store = CleanupStore(env_goals()[:1])
    store.fail = "aspirations-query.sh"
    line, rows = m.check(root(home), store, apply=True, asp="asp-7")  # never aborts
    assert line == "ENV: skipped (a member's home)" and rows == [] and store.skipped == []


def test_a_non_members_home_still_files(tmp_path):
    """No body verb beside the workspace: the old behaviour runs unchanged."""
    store = Store([{"key": "A"}, {"key": "B"}], ["A", "B"],
                  goals={("--description-contains", "B"): [{"goal_id": "g-1-2"}]})
    line, rows = m.check(root(tmp_path, local=False), store, apply=True, asp="asp-7")
    assert line.startswith("ENV: No .env.local found")
    assert [r["state"] for r in rows] == ["filed", "covered"]
    assert store.filed and store.updated == []


def test_a_members_home_cleans_no_goal_of_another_origin(tmp_path):
    """The cleanup's query filters by title; a goal that is not an env-missing
    one is untouched even in a member's home."""
    home = give_body(tmp_path)
    store = CleanupStore([{"goal_id": "g-9-1", "title": "Rewrite the boot skill"},
                          {"goal_id": "g-9-2", "title": "Add KEY to .env.local"}])
    line, rows = m.check(root(home), store, apply=True, asp="asp-7")
    assert line == "ENV: skipped (a member's home)" and store.skipped == ["g-9-2"]


def test_the_skip_note_names_the_superseding_goal():
    """The reason carried on the skipped goal names  and why it is skipped."""
    source = CMD_PY.read_text(encoding="utf-8")
    assert "superseded by g-374-17978" in source
    assert "a member's home gets no setup goals for a developer" in source
