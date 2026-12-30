"""Tests for world-jobs-tick.py - the wall-clock scheduler for the scripts a world registers (, U4).

A world lists scripts in world/config/tick-jobs.yaml; this tick decides WHEN each one runs on THIS box and
spawns it detached. The framework never learns what a job does, so these tests pin the promises that make a
scheduler safe to wire into every worker pass and every reducer close:

  - it is INERT until a world registers something, and a registry it cannot use is a NAMED problem, never a
    silent "no jobs" (an absent file is the only quiet case);
  - a registry is world-writable, so a job may only name a script INSIDE world/scripts, and its argv is a
    list of strings, never a shell line;
  - it stamps BEFORE it spawns, never starts a job still running, and a stamp that did not save means no
    spawn: a cadence gate whose stamp store fails must refuse, not run (rb-11208);
  - the verdict comes from what the run RETURNED, a timeout kills the job's whole process group, and the
    ledger holds counts, never a job's output;
  - it is fail-open: an error is one stderr line and exit 0, so no job can stall a loop.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_world_jobs_tick.py -q
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import _world_config  # noqa: E402


def _load(modname, filename):
    spec = importlib.util.spec_from_file_location(modname, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


TICK = _load("world_jobs_tick", "world-jobs-tick.py")
NOW = dt.datetime(2026, 11, 25, 9, 0, 0)


@pytest.fixture(autouse=True)
def world(tmp_path, monkeypatch):
    """Every test gets its own empty world, so none can read or start the real world's jobs."""
    w = tmp_path / "world"
    (w / "scripts").mkdir(parents=True)
    (w / "config").mkdir()
    monkeypatch.setattr(TICK, "WORLD_DIR", w)
    monkeypatch.setenv("MIND_WORLD", str(w))
    _world_config.clear_cache()
    yield w
    _world_config.clear_cache()


@pytest.fixture(autouse=True)
def _hermetic(tmp_path, monkeypatch):
    monkeypatch.setattr(TICK, "_now", lambda: NOW)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setenv("WJT_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("WJT_LEDGER_PATH", str(tmp_path / "logs" / "ledger.jsonl"))
    monkeypatch.setenv("WJT_ALLOW", "1")        # the tick is inert under pytest unless a test asks for it
    monkeypatch.setenv("WJT_CORE_REGISTRY", str(tmp_path / "core-tick-jobs.yaml"))   # no such file: the real framework jobs never leak in


@pytest.fixture
def spawns(monkeypatch):
    calls = []

    def fake(name, source):
        calls.append((name, source))
        return True

    monkeypatch.setattr(TICK, "_spawn", fake)
    return calls


def iso(when):
    return when.strftime("%Y-%m-%dT%H:%M:%S")


def ago(minutes):
    return iso(NOW - dt.timedelta(minutes=minutes))


def put_script(world, rel="job.py", body="import sys\nsys.exit(0)\n"):
    path = world / "scripts" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def put_registry(world, jobs=None, text=None):
    path = world / "config" / "tick-jobs.yaml"
    path.write_text(text if text is not None else yaml.safe_dump({"jobs": jobs}), encoding="utf-8")
    _world_config.clear_cache()
    return path


def job(**over):
    base = {"name": "widget-sync", "script": "job.py", "interval_minutes": 15}
    base.update(over)
    return base


def parsed(world, **over):
    """A Job built through the real parser, so a test never hand-builds a shape the parser would refuse."""
    put_script(world)
    jobs, problems = TICK.parse_jobs({"jobs": [job(**over)]}, world / "scripts")
    assert not problems, problems
    return jobs[0]


def tick_args(**over):
    ns = dict(tick=True, run=False, validate=False, job=None, force=False, dry_run=False, status=False, json=False,
              source="test", show_output=False)
    ns.update(over)
    return argparse.Namespace(**ns)


def state_dir():
    return Path(os.environ["WJT_STATE_DIR"])


def state_of(name):
    path = state_dir() / f"{name}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def put_state(name, **fields):
    state_dir().mkdir(parents=True, exist_ok=True)
    (state_dir() / f"{name}.json").write_text(json.dumps(fields), encoding="utf-8")


def ledger():
    path = Path(os.environ["WJT_LEDGER_PATH"])
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.is_file() else []


# ------------------------------------------------------------------------------------ the registry ----
def test_an_absent_registry_is_inert_and_quiet(world):
    assert not (world / "config" / "tick-jobs.yaml").exists()
    assert TICK.load_jobs() == ([], [])


@pytest.mark.parametrize("text", ["", "# nothing registered yet\n", "jobs: []\n", "jobs:\n"])
def test_an_empty_registry_is_inert_and_quiet(world, text):
    put_registry(world, text=text)
    assert TICK.load_jobs() == ([], [])


@pytest.mark.parametrize("text", ["jobs: [unclosed\n", "- a\n- list\n", "just a scalar\n"])
def test_a_registry_the_loader_cannot_use_is_a_named_problem(world, text):
    put_registry(world, text=text)
    jobs, problems = TICK.load_jobs()
    assert jobs == []
    assert len(problems) == 1 and "not a readable mapping" in problems[0]


def test_a_misspelt_top_level_key_is_a_named_problem(world):
    put_script(world)
    put_registry(world, text=yaml.safe_dump({"job": [job()]}))          # "job:" where "jobs:" was meant
    jobs, problems = TICK.load_jobs()
    assert jobs == []
    assert len(problems) == 1 and "unknown top-level key(s): job" in problems[0]


def test_a_valid_job_parses_with_its_defaults(world):
    script = put_script(world)
    put_registry(world, [job()])
    jobs, problems = TICK.load_jobs()
    assert problems == []
    only = jobs[0]
    assert (only.name, only.args, only.interval_minutes, only.timeout_s, only.agents, only.enabled) == (
        "widget-sync", (), 15.0, 600, None, True)
    assert only.script == script.resolve()


def test_every_field_is_read(world):
    put_script(world, "tools/run.sh", "echo ok\n")
    only = parsed(world, script="tools/run.sh", args=["--a", "b c"], interval_minutes=2.5, timeout_s=120,
                  agents=["Alpha", " bravo "], enabled=False)
    assert only.args == ("--a", "b c")
    assert only.interval_minutes == 2.5 and only.timeout_s == 120
    assert only.agents == ("alpha", "bravo") and only.enabled is False


BAD = [
    ({"bogus": 1}, "unknown key"),
    ({"name": "Bad Name"}, "name must be kebab-case"),
    ({"name": ""}, "name must be kebab-case"),
    ({"name": 5}, "name must be kebab-case"),
    ({"name": "-lead"}, "name must be kebab-case"),
    ({"name": "x" * 64}, "name must be kebab-case"),
    ({"script": ""}, "script is missing"),
    ({"script": None}, "script is missing"),
    ({"script": "../escape.py"}, "'..'"),
    ({"script": "a/../job.py"}, "'..'"),
    ({"script": "/abs/job.py"}, "relative path"),
    ({"script": "C:/job.py"}, "relative path"),
    ({"script": "dir\\job.py"}, "relative path"),
    ({"script": "job.txt"}, "end in .py or .sh"),
    ({"script": "missing.py"}, "does not exist"),
    ({"args": "run"}, "list of strings"),
    ({"args": [1]}, "list of strings"),
    ({"args": None}, "list of strings"),
    ({"args": ["a\0b"]}, "list of strings"),
    ({"interval_minutes": 0}, "interval_minutes"),
    ({"interval_minutes": 0.5}, "interval_minutes"),
    ({"interval_minutes": 10081}, "interval_minutes"),
    ({"interval_minutes": True}, "interval_minutes"),
    ({"interval_minutes": "5"}, "interval_minutes"),
    ({"interval_minutes": None}, "interval_minutes"),
    ({"timeout_s": 9}, "timeout_s"),
    ({"timeout_s": 3601}, "timeout_s"),
    ({"timeout_s": 1.5}, "timeout_s"),
    ({"timeout_s": True}, "timeout_s"),
    ({"timeout_s": "60"}, "timeout_s"),
    ({"agents": []}, "agents"),
    ({"agents": "alpha"}, "agents"),
    ({"agents": [1]}, "agents"),
    ({"agents": ["  "]}, "agents"),
    ({"boxes": []}, "boxes must be a non-empty list"),
    ({"boxes": "box-a"}, "boxes must be a non-empty list"),
    ({"boxes": [1]}, "boxes must be a non-empty list"),
    ({"boxes": ["--"]}, "boxes must be a non-empty list"),
    ({"boxes": [""]}, "boxes must be a non-empty list"),
    ({"enabled": "false"}, "enabled"),
    ({"enabled": 1}, "enabled"),
    ({"enabled": None}, "enabled"),
]


@pytest.mark.parametrize("over,fragment", BAD)
def test_a_bad_entry_is_skipped_and_named_and_its_neighbour_still_runs(world, over, fragment):
    put_script(world)
    jobs, problems = TICK.parse_jobs({"jobs": [job(**over), job(name="good-job")]}, world / "scripts")
    assert [j.name for j in jobs] == ["good-job"]
    assert len(problems) == 1 and fragment in problems[0]


@pytest.mark.parametrize("over", [{"interval_minutes": 1}, {"interval_minutes": 10080}, {"timeout_s": 10},
                                  {"timeout_s": 3600}])
def test_the_bounds_are_inclusive(world, over):
    parsed(world, **over)           # parsed() asserts there is no problem


def test_duplicate_names_keep_the_first_and_name_the_second(world):
    put_script(world)
    put_script(world, "other.py")
    jobs, problems = TICK.parse_jobs({"jobs": [job(), job(script="other.py")]}, world / "scripts")
    assert len(jobs) == 1 and jobs[0].script.name == "job.py"
    assert len(problems) == 1 and "duplicate name" in problems[0]


def test_jobs_that_is_not_a_list_is_a_problem(world):
    jobs, problems = TICK.parse_jobs({"jobs": {"widget-sync": {}}}, world / "scripts")
    assert jobs == [] and problems == ["jobs is not a list"]


def test_a_nested_script_path_is_allowed(world):
    put_script(world, "tools/deep/run.py")
    assert parsed(world, script="tools/deep/run.py").script.name == "run.py"


def test_a_symlink_out_of_world_scripts_is_refused(world, tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text("pass\n", encoding="utf-8")
    put_script(world)
    try:
        (world / "scripts" / "escape.py").symlink_to(outside)
        (world / "scripts" / "inside.py").symlink_to(world / "scripts" / "job.py")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are unavailable here")
    jobs, problems = TICK.parse_jobs({"jobs": [job(name="out", script="escape.py"),
                                               job(name="in", script="inside.py")]}, world / "scripts")
    assert [j.name for j in jobs] == ["in"]                      # the control: a link that stays inside is fine
    assert len(problems) == 1 and "not a file inside world/scripts" in problems[0]


# ------------------------------------------------------------------------------------ the decision ----
@pytest.mark.parametrize("over,state,agent,force,want", [
    ({"enabled": False}, {}, "alpha", False, (False, "disabled")),
    ({"agents": ["alpha"]}, {}, "", False, (False, "not-applicable-unbound")),
    ({"agents": ["alpha"]}, {}, "bravo", False, (False, "other-agent")),
    ({"agents": ["alpha"]}, {}, "ALPHA", False, (True, "due")),
    ({}, {}, "", False, (True, "due")),                                      # no filter: it runs unbound
    ({}, {"last_start": ago(14)}, "alpha", False, (False, "not-due")),
    ({}, {"last_start": ago(15)}, "alpha", False, (True, "due")),            # the interval is >=, never >
    ({}, {"last_start": ago(1)}, "alpha", True, (True, "due")),              # --force skips the interval ...
    ({}, {"last_start": "garbage"}, "alpha", False, (True, "due")),          # an unreadable stamp runs, never wedges
    ({}, {"running_since": ago(5)}, "alpha", False, (False, "already-running")),
    ({}, {"running_since": ago(5)}, "alpha", True, (False, "already-running")),   # ... and nothing else
    ({}, {"running_since": ago(14)}, "alpha", False, (False, "already-running")),  # 600 s timeout + 300 s margin
    ({}, {"running_since": ago(15)}, "alpha", False, (True, "due")),              # stale at exactly the margin
    ({"timeout_s": 60}, {"running_since": ago(5)}, "alpha", False, (False, "already-running")),
    ({"timeout_s": 60}, {"running_since": ago(6)}, "alpha", False, (True, "due")),
    ({"enabled": False, "agents": ["alpha"]}, {"running_since": ago(1)}, "bravo", True, (False, "disabled")),
])
def test_decide_matrix(world, over, state, agent, force, want):
    assert TICK.decide(parsed(world, **over), state, agent, NOW, force) == want


# ---------------------------------------------------------------------------------------- the tick ----
def test_claim_is_stamped_before_the_spawn(world, monkeypatch):
    put_script(world)
    put_registry(world, [job()])
    seen = []

    def fake(name, source):
        seen.append((name, source, state_of(name)))      # what a crashing spawn would leave behind
        return True

    monkeypatch.setattr(TICK, "_spawn", fake)
    assert TICK.do_tick(tick_args(source="close")) == 0
    name, source, at_spawn = seen[0]
    assert (name, source) == ("widget-sync", "close")
    assert at_spawn["last_start"] == iso(NOW) and at_spawn["running_since"] == iso(NOW)
    assert at_spawn["last_source"] == "close"


def test_a_stamp_that_did_not_save_spawns_nothing(world, spawns, monkeypatch, capsys):
    put_script(world)
    put_registry(world, [job()])
    monkeypatch.setattr(TICK, "save_state", lambda path, state: False)
    assert TICK.do_tick(tick_args()) == 0
    assert spawns == []
    assert "could not be saved, so no run is started" in capsys.readouterr().err


def test_an_unwritable_state_dir_spawns_nothing(world, spawns, tmp_path, monkeypatch):
    put_script(world)
    put_registry(world, [job()])
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("WJT_STATE_DIR", str(blocker / "state"))      # a directory cannot be made under a file
    assert TICK.do_tick(tick_args()) == 0
    assert spawns == []


def test_only_due_jobs_spawn(world, spawns):
    put_script(world)
    put_registry(world, [job(name="due-one"), job(name="not-due"), job(name="off", enabled=False)])
    put_state("not-due", last_start=ago(1))
    assert TICK.do_tick(tick_args()) == 0
    assert spawns == [("due-one", "test")]
    assert state_of("not-due") == {"last_start": ago(1)}            # a job that did not run is not re-stamped
    assert state_of("off") == {}


def test_a_narrowed_tick_starts_only_its_job_and_every_gate_still_applies(world, spawns, capsys):
    put_script(world)
    put_registry(world, [job(name="named"), job(name="other"), job(name="off", enabled=False)])
    assert TICK.do_tick(tick_args(job="named")) == 0
    assert spawns == [("named", "test")] and state_of("other") == {}  # the other due job is neither started nor stamped
    assert TICK.do_tick(tick_args(job="named")) == 0                  # the claim and the interval gate still hold
    assert TICK.do_tick(tick_args(job="off")) == 0                    # and so does the enabled gate
    assert spawns == [("named", "test")]
    capsys.readouterr()
    assert TICK.do_tick(tick_args(job="no-such", dry_run=True)) == 0
    out = capsys.readouterr()
    assert json.loads(out.out)["decisions"] == [] and "--job no-such: no usable registry entry" in out.err


def test_a_failed_spawn_clears_the_claim_and_counts_a_failure(world, monkeypatch):
    put_script(world)
    put_registry(world, [job()])
    monkeypatch.setattr(TICK, "_spawn", lambda name, source: False)
    assert TICK.do_tick(tick_args()) == 0
    st = state_of("widget-sync")
    assert "running_since" not in st                  # nothing is running, so nothing blocks the next interval
    assert st["last_verdict"] == "spawn-error" and st["consecutive_failures"] == 1
    assert st["last_start"] == iso(NOW)               # stamped: a failing spawn waits an interval, never a hot loop


def test_a_run_still_going_is_not_started_twice(world, spawns):
    put_script(world)
    put_registry(world, [job()])
    TICK.do_tick(tick_args())
    TICK.do_tick(tick_args(force=True))                # force skips the interval; the claim still holds
    assert spawns == [("widget-sync", "test")]


def test_dry_run_writes_nothing_and_leaves_the_warning_for_the_real_tick(world, spawns, capsys):
    put_script(world)
    put_registry(world, [job(), job(name="bad-key", bogus=1)])
    assert TICK.do_tick(tick_args(dry_run=True)) == 0
    first = capsys.readouterr()
    assert spawns == [] and (not state_dir().exists() or not list(state_dir().iterdir()))
    report = json.loads(first.out)
    assert report["decisions"] == [{"job": "widget-sync", "due": True, "reason": "due"}]
    assert len(report["problems"]) == 1
    assert "WARN: job 'bad-key'" in first.err
    TICK.do_tick(tick_args())                          # the once-only warning was NOT used up by the dry run
    assert "WARN: job 'bad-key'" in capsys.readouterr().err


def test_registry_problems_are_warned_once_but_reported_every_tick(world, spawns, capsys):
    put_script(world)
    put_registry(world, [job(), job(name="bad-key", bogus=1)])
    TICK.do_tick(tick_args())
    one = capsys.readouterr()
    reg = state_dir() / "_registry.json"
    os.utime(reg, (1, 1))                              # an unchanged registry must not be rewritten each pass
    TICK.do_tick(tick_args())
    two = capsys.readouterr()
    assert "WARN: job 'bad-key'" in one.err and "WARN" not in two.err
    assert "problems" in json.loads(one.out) and "problems" in json.loads(two.out)
    assert reg.stat().st_mtime == 1


def test_a_new_problem_is_named_without_repeating_the_old_one(world, spawns, capsys):
    put_script(world)
    put_registry(world, [job(), job(name="bad-one", bogus=1)])
    TICK.do_tick(tick_args())
    capsys.readouterr()
    put_registry(world, [job(), job(name="bad-one", bogus=1), job(name="bad-two", bogus=2)])
    TICK.do_tick(tick_args())
    err = capsys.readouterr().err
    assert "WARN: job 'bad-two'" in err and "bad-one" not in err      # only what is new is named
    put_registry(world, [job()])                                       # the problems are fixed ...
    TICK.do_tick(tick_args())
    capsys.readouterr()
    put_registry(world, [job(), job(name="bad-one", bogus=1)])         # ... and one returns: named again
    TICK.do_tick(tick_args())
    assert "WARN: job 'bad-one'" in capsys.readouterr().err


def test_a_tick_with_nothing_to_say_prints_nothing(world, spawns, capsys):
    put_script(world)
    put_registry(world, [job()])
    put_state("widget-sync", last_start=ago(1))
    assert TICK.do_tick(tick_args()) == 0
    out = capsys.readouterr()
    assert out.out == "" and out.err == "" and spawns == []


def test_the_tick_names_what_it_spawned(world, spawns, capsys):
    put_script(world)
    put_registry(world, [job()])
    TICK.do_tick(tick_args())
    assert json.loads(capsys.readouterr().out) == {"op": "world-jobs-tick", "spawned": ["widget-sync"]}


@pytest.mark.parametrize("n,reported", [(2, False), (3, True), (7, True)])
def test_a_job_failing_three_times_running_is_reported(world, spawns, capsys, n, reported):
    put_script(world)
    put_registry(world, [job()])
    put_state("widget-sync", last_start=ago(1), consecutive_failures=n, last_verdict="failed", last_rc=3,
              last_end=ago(1))
    TICK.do_tick(tick_args())
    out = capsys.readouterr().out
    if not reported:
        assert out == ""
        return
    bad = json.loads(out)["failing"]
    assert bad == [{"job": "widget-sync", "consecutive_failures": n, "last_verdict": "failed", "last_rc": 3,
                    "last_end": ago(1)}]


def test_the_tick_is_inert_under_pytest_unless_allowed(world, spawns, monkeypatch):
    put_script(world)
    put_registry(world, [job()])
    monkeypatch.delenv("WJT_ALLOW")
    assert os.environ.get("PYTEST_CURRENT_TEST")                    # pytest sets it for the test's duration
    assert TICK.do_tick(tick_args()) == 0
    assert spawns == [] and state_of("widget-sync") == {}
    monkeypatch.setenv("WJT_ALLOW", "1")                            # the control: the same call, now allowed
    TICK.do_tick(tick_args())
    assert spawns == [("widget-sync", "test")]


def test_the_agents_filter_follows_the_bound_agent(world, spawns, monkeypatch):
    put_script(world)
    put_registry(world, [job(agents=["alpha"])])
    monkeypatch.setenv("MIND_AGENT", "bravo")
    TICK.do_tick(tick_args())
    monkeypatch.delenv("MIND_AGENT")
    TICK.do_tick(tick_args())
    assert spawns == []
    monkeypatch.setenv("MIND_AGENT", "alpha")
    TICK.do_tick(tick_args())
    assert spawns == [("widget-sync", "test")]


def test_a_corrupt_state_file_means_run_not_wedge(world, spawns):
    put_script(world)
    put_registry(world, [job()])
    state_dir().mkdir(parents=True)
    (state_dir() / "widget-sync.json").write_text("{not json", encoding="utf-8")
    TICK.do_tick(tick_args())
    assert spawns == [("widget-sync", "test")]
    assert state_of("widget-sync")["last_start"] == iso(NOW)        # and the file is whole JSON again


# ---------------------------------------------------------------------------------------- the spawn ----
def test_spawn_is_detached_with_no_inherited_stdio(monkeypatch):
    seen = {}

    class FakePopen:
        def __init__(self, argv, **kwargs):
            seen["argv"], seen["kwargs"] = argv, kwargs

    monkeypatch.setattr(TICK.subprocess, "Popen", FakePopen)
    assert TICK._spawn("widget-sync", "src") is True
    argv, kwargs = seen["argv"], seen["kwargs"]
    assert argv[0] == sys.executable and argv[1].endswith("world-jobs-tick.py")
    assert argv[2:] == ["--run", "--job", "widget-sync", "--source", "src"]
    for stream in ("stdin", "stdout", "stderr"):
        assert kwargs[stream] is TICK.subprocess.DEVNULL
    assert kwargs["cwd"] == str(TICK.PROJECT_ROOT)
    if os.name == "nt":
        assert kwargs["creationflags"] == 0x08000000 | 0x00000200       # a console with no window, never none
    else:
        assert kwargs["start_new_session"] is True


def test_a_spawn_that_raises_is_false_not_an_exception(monkeypatch, capsys):
    def boom(*a, **k):
        raise OSError("no process slots")

    monkeypatch.setattr(TICK.subprocess, "Popen", boom)
    assert TICK._spawn("widget-sync", "src") is False
    assert "could not spawn widget-sync" in capsys.readouterr().err


# ------------------------------------------------------------------------------------------ the run ----
def test_a_run_that_exits_zero_is_ok_and_leaves_one_ledger_line(world):
    put_script(world, body="print('hi')\n")
    put_registry(world, [job(timeout_s=30)])
    put_state("widget-sync", running_since=ago(1))
    record = TICK.do_run("widget-sync", "t")
    assert (record["verdict"], record["rc"], record["out_bytes"], record["err_bytes"]) == ("ok", 0, 3, 0)
    st = state_of("widget-sync")
    assert "running_since" not in st                  # the claim is released by the run that held it
    assert (st["last_verdict"], st["last_rc"], st["runs"], st["consecutive_failures"]) == ("ok", 0, 1, 0)
    lines = ledger()
    assert len(lines) == 1 and lines[0]["job"] == "widget-sync" and lines[0]["agent"] == "alpha"
    assert lines[0]["source"] == "t" and lines[0]["verdict"] == "ok"


def test_a_failing_run_counts_up_and_the_next_ok_resets(world):
    put_script(world, body="import sys\nsys.exit(3)\n")
    put_registry(world, [job(timeout_s=30)])
    assert TICK.do_run("widget-sync", "t")["verdict"] == "failed"
    assert TICK.do_run("widget-sync", "t")["rc"] == 3
    assert state_of("widget-sync")["consecutive_failures"] == 2
    put_script(world, body="pass\n")
    assert TICK.do_run("widget-sync", "t")["verdict"] == "ok"
    st = state_of("widget-sync")
    assert st["consecutive_failures"] == 0 and st["runs"] == 3


def test_a_timeout_is_a_verdict_and_the_registry_timeout_is_the_one_enforced(world, monkeypatch):
    put_script(world)
    put_registry(world, [job(timeout_s=120)])
    asked = []

    def fake_execute(cmd, timeout_s):
        asked.append(timeout_s)
        return TICK.Result(None, "", "", True)

    monkeypatch.setattr(TICK, "execute", fake_execute)
    record = TICK.do_run("widget-sync", "t")
    assert asked == [120]
    assert record["verdict"] == "timeout" and record["rc"] is None
    assert state_of("widget-sync")["consecutive_failures"] == 1


def test_a_job_removed_since_the_tick_is_not_found(world):
    put_registry(world, [])
    record = TICK.do_run("ghost", "t")
    assert record["verdict"] == "not-found"
    assert state_of("ghost")["consecutive_failures"] == 1


def test_args_and_environment_reach_the_job_without_a_shell(world, tmp_path, monkeypatch):
    out = tmp_path / "seen.json"
    put_script(world, body="import json, os, sys\nopen(os.environ['WJT_TEST_OUT'], 'w').write(json.dumps(sys.argv[1:]))\n")
    put_registry(world, [job(args=["--flag", "two words", "$HOME"], timeout_s=30)])
    monkeypatch.setenv("WJT_TEST_OUT", str(out))
    assert TICK.do_run("widget-sync", "t")["verdict"] == "ok"
    assert json.loads(out.read_text(encoding="utf-8")) == ["--flag", "two words", "$HOME"]


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_a_shell_job_runs_through_the_runtime_bash_resolver(world):
    put_script(world, "job.sh", "echo ok\n")
    put_registry(world, [job(script="job.sh", timeout_s=30)])
    record = TICK.do_run("widget-sync", "t")
    assert record["verdict"] == "ok" and record["out_bytes"] == 3


def test_job_output_never_reaches_the_ledger_or_the_state(world, tmp_path, capsys):
    marker = "SENTINEL-OUTPUT-4417"
    put_script(world, body=f"import sys\nprint('{marker}')\nsys.stderr.write('{marker}')\nsys.exit(1)\n")
    put_registry(world, [job(timeout_s=30)])
    record = TICK.do_run("widget-sync", "t")
    assert record["out_bytes"] > 0 and record["err_bytes"] > 0
    seen = capsys.readouterr()
    assert marker not in seen.out + seen.err                       # nothing is echoed by default
    kept = Path(os.environ["WJT_LEDGER_PATH"]).read_text(encoding="utf-8") + json.dumps(state_of("widget-sync"))
    assert marker not in kept
    TICK.do_run("widget-sync", "t", show_output=True)              # the control: the job DID print it
    shown = capsys.readouterr()
    assert marker in shown.out and marker in shown.err
    assert marker not in Path(os.environ["WJT_LEDGER_PATH"]).read_text(encoding="utf-8")


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:                                                           # a zombie is dead for this purpose
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return True


@pytest.mark.skipif(os.name == "nt", reason="process groups are POSIX")
def test_a_timeout_kills_the_jobs_whole_process_group(tmp_path):
    pidfile = tmp_path / "grandchild.pid"
    code = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pidfile)!r}, 'w').write(str(child.pid))\n"
        "time.sleep(60)\n"
    )
    result = TICK.execute([sys.executable, "-c", code], 2)
    assert result.timed_out and result.rc is None and TICK.verdict_of(result) == "timeout"
    pid = int(pidfile.read_text())
    for _ in range(40):
        if not _alive(pid):
            break
        time.sleep(0.1)
    else:
        os.kill(pid, 9)
        pytest.fail("the grandchild outlived the job's timeout")


def test_a_program_that_cannot_start_is_a_result_not_an_exception():
    result = TICK.execute([str(Path("/nonexistent") / "no-such-binary")], 5)
    assert result.rc is None and not result.timed_out and result.err
    assert TICK.verdict_of(result) == "spawn-error"


@pytest.mark.parametrize("result,want", [
    (("rc", 0, False), "ok"), (("rc", 1, False), "failed"), (("rc", 255, False), "failed"),
    (("rc", None, True), "timeout"), (("rc", None, False), "spawn-error"),
])
def test_verdict_of(result, want):
    _, rc, timed_out = result
    assert TICK.verdict_of(TICK.Result(rc, "", "", timed_out)) == want


# ----------------------------------------------------------------------------------------- the ledger ----
def test_the_ledger_bounds_itself(tmp_path, monkeypatch):
    path = tmp_path / "bounded.jsonl"
    monkeypatch.setattr(TICK, "LEDGER_MAX_BYTES", 2000)
    monkeypatch.setattr(TICK, "LEDGER_KEEP_LINES", 5)
    for i in range(100):
        TICK.append_record(path, {"i": i, "pad": "x" * 50})
    lines = path.read_text(encoding="utf-8").splitlines()
    rows = [json.loads(line) for line in lines]                    # no torn line
    assert len(rows) < 100 and rows[-1]["i"] == 99
    assert [r["i"] for r in rows] == list(range(rows[0]["i"], 100))      # the newest are kept, in order
    assert path.stat().st_size <= 2000 + 100


# ------------------------------------------------------------------------------------------ the status ----
def test_status_json_reports_state_and_problems(world, capsys):
    put_script(world)
    put_registry(world, [job(), job(name="bad-key", bogus=1)])
    put_state("widget-sync", last_start=ago(3), last_verdict="failed", last_rc=3, consecutive_failures=2, runs=4)
    assert TICK.do_status(True) == 0
    report = json.loads(capsys.readouterr().out)
    row = report["jobs"][0]
    assert (row["job"], row["last_verdict"], row["last_rc"], row["consecutive_failures"], row["runs"]) == (
        "widget-sync", "failed", 3, 2, 4)
    assert len(report["problems"]) == 1


def test_status_with_no_registry_says_so(capsys):
    assert TICK.do_status(False) == 0
    assert "no jobs registered" in capsys.readouterr().out


# -------------------------------------------------------------------------------------------- main ----
def test_main_is_fail_open(monkeypatch, capsys):
    def boom(args):
        raise RuntimeError("the registry exploded")

    monkeypatch.setattr(TICK, "do_tick", boom)
    monkeypatch.setattr(sys, "argv", ["world-jobs-tick.py", "--tick"])
    assert TICK.main() == 0
    assert "RuntimeError: the registry exploded" in capsys.readouterr().err


def test_main_run_without_a_job_is_a_noop(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["world-jobs-tick.py", "--run"])
    assert TICK.main() == 0
    assert "--run needs --job" in capsys.readouterr().err


def test_main_with_no_mode_prints_usage_and_exits_zero(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["world-jobs-tick.py"])
    assert TICK.main() == 0
    assert "usage" in capsys.readouterr().err.lower()


# ------------------------------------------------------------------------------------------ end to end ----
def test_a_real_tick_runs_a_real_job_detached(world, tmp_path, monkeypatch):
    marker = tmp_path / "ran.txt"
    put_script(world, body="import os, time\ntime.sleep(4)\nopen(os.environ['WJT_TEST_MARKER'], 'w').write('done')\n")
    put_registry(world, [job(timeout_s=60)])
    monkeypatch.setenv("WJT_TEST_MARKER", str(marker))
    began = time.time()
    assert TICK.do_tick(tick_args(source="e2e")) == 0
    assert time.time() - began < 3                                 # the tick returned while the job still sleeps
    assert state_of("widget-sync")["running_since"] == iso(NOW)    # claimed, and not yet reported
    deadline = time.time() + 40
    while time.time() < deadline and not ledger():
        time.sleep(0.2)
    assert ledger(), "the detached run never reported"
    record = ledger()[0]
    assert (record["verdict"], record["rc"], record["source"]) == ("ok", 0, "e2e")
    assert marker.read_text(encoding="utf-8") == "done"
    assert "running_since" not in state_of("widget-sync")


# ----------------------------------------------------------------------------------------------- wiring ----
REPO = SCRIPTS.parent.parent


def test_the_reducer_close_ticks_the_world_in_the_shape_the_other_ticks_use():
    text = (SCRIPTS / "iteration-close.sh").read_text(encoding="utf-8")
    shape = re.compile(
        r'python3 "\$\(_winpath "\$SCRIPT_DIR/world-jobs-tick\.py"\)" --tick --source iteration-close \\\n'
        r'\s+2>>"\$CORE_ROOT/logs/iteration-close-stderr\.log" \|\| true')
    assert len(shape.findall(text)) == 1, "iteration-close.sh must tick the world's jobs once, fail-open"


def test_init_world_seeds_a_registry_that_is_inert_and_quiet(world):
    text = (SCRIPTS / "init-world.sh").read_text(encoding="utf-8")
    block = re.search(r"seed_needed \"\$WORLD/config/tick-jobs\.yaml\"; then cat > \"\$WORLD/config/tick-jobs\.yaml\" << 'EOF'\n"
                      r"(.*?)\nEOF\nfi", text, re.S)
    assert block, "init-world.sh no longer seeds config/tick-jobs.yaml"
    assert yaml.safe_load(block.group(1)) == {"jobs": []}
    put_registry(world, text=block.group(1) + "\n")
    assert TICK.load_jobs() == ([], [])


def test_the_convention_names_every_registry_key():
    text = (REPO / "core" / "config" / "conventions" / "world-tick-jobs.md").read_text(encoding="utf-8")
    missing = [key for key in sorted(TICK.JOB_KEYS) if f"{key}:" not in text]
    assert not missing, f"the convention's registry example no longer shows {missing}"


# ------------------------------------------------------------------------------------------------ validate --
# --validate dry-parses every registered job's script args under a parse-only sentinel (WJT_VALIDATE=1) before a
# registry edit lands. The sentinel is the job's contract: a script that honors it parses its argv and exits without
# its side effects; a script that ignores it runs for real, so the sentinel is opt-in per job. These tests pin the
# three shapes the tick must get right: all-parse -> rc 0, any-refusal -> rc 1 with one line per refusal, and a
# missing script -> a refusal naming the missing file.


def test_validate_of_an_all_parse_registry_exits_zero(world, capsys):
    """Every registered job's argv parses under the sentinel: exit 0, one summary line on stdout."""
    # A job script that honors WJT_VALIDATE: parses argv, prints a marker, exits 0 without side effects.
    put_script(world, "job.py",
               "import os, sys\n"
               "if os.environ.get('WJT_VALIDATE') == '1':\n"
               "    print('parse-only marker')\n"
               "    sys.exit(0)\n"
               "sys.exit(0)\n")
    put_registry(world, [job()])
    assert TICK.do_validate(tick_args(validate=True)) == 0
    out = capsys.readouterr().out
    assert "VALIDATE: all 1 registered job(s) parse OK" in out


def test_validate_refuses_a_bad_flag_pair_and_names_the_job(world, capsys):
    """A job whose argv is refused (argparse error, rc 2) makes --validate exit 1 and name the job + the error line."""
    # A job script that refuses a mutually-exclusive flag pair under argparse (the dev-sequencer --batch-merge + --batch-plan shape).
    put_script(world, "job.py",
               "import argparse, os, sys\n"
               "ap = argparse.ArgumentParser()\n"
               "g = ap.add_mutually_exclusive_group()\n"
               "g.add_argument('--batch-merge', action='store_true')\n"
               "g.add_argument('--batch-plan', action='store_true')\n"
               "a = ap.parse_args()\n"
               "if a.batch_merge and a.batch_plan:\n"
               "    ap.error('--batch-merge plans by itself: --batch-plan is for a tick that merges nothing')\n"
               "if os.environ.get('WJT_VALIDATE') == '1':\n"
               "    sys.exit(0)\n"
               "sys.exit(0)\n")
    put_registry(world, [job(args=["tick", "--batch-merge", "--batch-plan"])])
    assert TICK.do_validate(tick_args(validate=True)) == 1
    err = capsys.readouterr().err
    assert "VALIDATE REFUSED: widget-sync: argv refused" in err
    # argparse's own refusal line (the last stderr line) names the refused argument, not the ap.error message.
    assert "not allowed with argument --batch-merge" in err


def test_validate_names_a_missing_script_as_a_problem(world, capsys):
    """A registry entry whose script file was removed is named by the parser as a PROBLEM (exit 1), not a silent skip."""
    # No script file written: the registry names job.py but it does not exist. The parser's _resolve_script
    # names it as a problem, so do_validate reports it as a VALIDATE PROBLEM, not a VALIDATE REFUSED.
    put_registry(world, [job(script="job.py")])
    assert TICK.do_validate(tick_args(validate=True)) == 1
    err = capsys.readouterr().err
    assert "VALIDATE PROBLEM:" in err
    assert "script job.py does not exist" in err


def test_validate_of_an_empty_registry_exits_zero_with_a_note(world, capsys):
    """An absent or empty registry is inert: exit 0 with a note, not a refusal."""
    put_registry(world, text="jobs: []\n")
    assert TICK.do_validate(tick_args(validate=True)) == 0
    out = capsys.readouterr().out
    assert "VALIDATE: no jobs registered" in out


def test_validate_names_a_registry_problem(world, capsys):
    """A registry the loader cannot use (a YAML error) is a VALIDATE PROBLEM, exit 1."""
    put_registry(world, text="jobs: [unclosed\n")
    assert TICK.do_validate(tick_args(validate=True)) == 1
    err = capsys.readouterr().err
    assert "VALIDATE PROBLEM:" in err


def test_validate_runs_each_job_under_the_sentinel(world, monkeypatch):
    """The sentinel WJT_VALIDATE=1 is set in the child's env, so a job that honors it parses without side effects."""
    # A job script that writes a marker file ONLY when the sentinel is absent (proving the sentinel was set).
    marker = world / "side-effect-marker"
    put_script(world, "job.py",
               "import os, sys\n"
               "if os.environ.get('WJT_VALIDATE') != '1':\n"
               "    open(" + repr(str(marker)) + ", 'w').write('side effect ran')\n"
               "sys.exit(0)\n")
    put_registry(world, [job()])
    assert TICK.do_validate(tick_args(validate=True)) == 0
    assert not marker.exists(), "the sentinel was not set: the job ran for real"


def test_validate_does_not_run_a_job_whose_script_ignores_the_sentinel(world, capsys):
    """A script that never names WJT_VALIDATE would run for real under it, so --validate names the job and does not start it."""
    marker = world / "ran-for-real"
    put_script(world, "job.py", "open(" + repr(str(marker)) + ", 'w').write('side effect ran')\n")
    put_registry(world, [job()])
    assert TICK.do_validate(tick_args(validate=True)) == 0, "a job that cannot be validated is not a refusal"
    out = capsys.readouterr().out
    assert not marker.exists(), "--validate ran a job whose script does not read the sentinel"
    assert "VALIDATE NOT VALIDATABLE: widget-sync" in out
    assert "VALIDATE: 0 of 1 registered job(s) parse OK; 1 not validatable, not run" in out


def test_validate_checks_the_jobs_that_opt_in_and_names_the_rest(world, capsys):
    """One job opts in and parses, one does not: the first is checked, the second is named and never started."""
    marker = world / "ran-for-real"
    put_script(world, "opted.py",
               "import os, sys\n"
               "if os.environ.get('WJT_VALIDATE') == '1':\n"
               "    sys.exit(0)\n"
               "sys.exit(0)\n")
    put_script(world, "plain.py", "open(" + repr(str(marker)) + ", 'w').write('side effect ran')\n")
    put_registry(world, [job(name="opted-sync", script="opted.py"), job(name="plain-sync", script="plain.py")])
    assert TICK.do_validate(tick_args(validate=True)) == 0
    out = capsys.readouterr().out
    assert not marker.exists(), "--validate ran a job whose script does not read the sentinel"
    assert "VALIDATE NOT VALIDATABLE: plain-sync" in out and "opted-sync" not in out.split("VALIDATE:")[0]
    assert "VALIDATE: 1 of 2 registered job(s) parse OK; 1 not validatable, not run" in out


def test_validate_still_refuses_an_opted_in_job_beside_one_it_cannot_check(world, capsys):
    """A refusal stays a refusal (exit 1) when another entry is not validatable, and both are named."""
    put_script(world, "opted.py",
               "import argparse, os, sys\n"
               "ap = argparse.ArgumentParser()\n"
               "ap.add_argument('--known', action='store_true')\n"
               "ap.parse_args()\n"
               "if os.environ.get('WJT_VALIDATE') == '1':\n"
               "    sys.exit(0)\n")
    put_script(world, "plain.py", "import sys\nsys.exit(0)\n")
    put_registry(world, [job(name="opted-sync", script="opted.py", args=["--unknown"]),
                         job(name="plain-sync", script="plain.py")])
    assert TICK.do_validate(tick_args(validate=True)) == 1
    captured = capsys.readouterr()
    assert "VALIDATE REFUSED: opted-sync: argv refused" in captured.err
    assert "VALIDATE NOT VALIDATABLE: plain-sync" in captured.out


def test_validate_wires_before_tick_in_main():
    """The CLI wiring check: --validate is checked before --status/--run/--tick, so a registry edit is validated first."""
    text = (SCRIPTS / "world-jobs-tick.py").read_text(encoding="utf-8")
    # The main() body must check args.validate before args.status, args.run, and args.tick.
    main_body = text[text.index("def main()"):]
    validate_pos = main_body.index("if args.validate:")
    status_pos = main_body.index("if args.status:")
    run_pos = main_body.index("if args.run:")
    tick_pos = main_body.index("if args.tick:")
    assert validate_pos < status_pos < run_pos < tick_pos, "--validate must be wired before the other modes"


# ------------------------------------------------------------------ the framework's own registry () ----
def put_core_registry(jobs=None, text=None):
    path = Path(os.environ["WJT_CORE_REGISTRY"])
    path.write_text(text if text is not None else yaml.safe_dump({"jobs": jobs}), encoding="utf-8")
    return path


@pytest.fixture
def core_scripts(tmp_path, monkeypatch):
    """A stand-in for core/scripts, so no test writes into the real one."""
    d = tmp_path / "core" / "scripts"
    d.mkdir(parents=True)
    monkeypatch.setattr(TICK, "SCRIPT_DIR", d)
    return d


def put_core_script(core_scripts, rel="job.py", body="import sys\nsys.exit(0)\n"):
    path = core_scripts / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def test_an_absent_core_registry_is_inert_and_quiet():
    assert not Path(os.environ["WJT_CORE_REGISTRY"]).exists()
    assert TICK.load_core() == ({}, [], [])
    assert TICK.load_jobs() == ([], [])


@pytest.mark.parametrize("text", ["", "# nothing yet\n", "jobs: []\n", "jobs:\n"])
def test_an_empty_core_registry_is_inert_and_quiet(text):
    put_core_registry(text=text)
    assert TICK.load_core() == ({}, [], [])


def test_a_core_job_parses_and_its_script_is_a_file_under_core_scripts(core_scripts):
    script = put_core_script(core_scripts, "sweep.sh", "exit 0\n")
    put_core_registry([job(name="repo-sweep", script="sweep.sh", interval_minutes=10080, timeout_s=1800)])
    _, jobs, problems = TICK.load_core()
    assert problems == []
    assert (jobs[0].name, jobs[0].interval_minutes, jobs[0].timeout_s) == ("repo-sweep", 10080.0, 1800)
    assert jobs[0].script == script.resolve()


@pytest.mark.parametrize("script,fragment", [("../escape.sh", "'..'"), ("missing.sh", "does not exist under core/scripts")])
def test_a_core_script_that_escapes_or_is_missing_is_named_with_core_scripts(core_scripts, script, fragment):
    put_core_script(core_scripts)
    put_core_registry([job(script=script)])
    _, jobs, problems = TICK.load_core()
    assert jobs == []
    assert len(problems) == 1 and problems[0].startswith("core registry: ") and fragment in problems[0]


def test_a_core_symlink_out_of_core_scripts_is_refused(core_scripts, tmp_path):
    outside = tmp_path / "outside.sh"
    outside.write_text("exit 0\n", encoding="utf-8")
    put_core_script(core_scripts)
    try:
        (core_scripts / "escape.sh").symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are unavailable here")
    put_core_registry([job(name="out", script="escape.sh"), job(name="in", script="job.py")])
    _, jobs, problems = TICK.load_core()
    assert [j.name for j in jobs] == ["in"]                      # the control: a script that stays inside is fine
    assert len(problems) == 1 and "not a file inside core/scripts" in problems[0]


@pytest.mark.parametrize("text,fragment", [
    ("jobs: [unclosed\n", "could not be parsed"),
    ("- a\n- list\n", "is not a mapping"),
    ("just a scalar\n", "is not a mapping"),
    ("job:\n  - name: x\n", "unknown top-level key(s): job"),
    ("jobs: 3\n", "jobs is not a list"),
])
def test_a_core_registry_the_loader_cannot_use_is_one_named_problem(core_scripts, text, fragment):
    put_core_registry(text=text)
    _, jobs, problems = TICK.load_core()
    assert jobs == [] and len(problems) == 1
    assert problems[0].startswith("core registry") and fragment in problems[0]


def test_an_unreadable_core_registry_is_one_named_problem(tmp_path, monkeypatch):
    a_directory = tmp_path / "a-directory"
    a_directory.mkdir()
    monkeypatch.setenv("WJT_CORE_REGISTRY", str(a_directory))
    _, jobs, problems = TICK.load_core()
    assert jobs == [] and len(problems) == 1 and "core registry unreadable" in problems[0]


def test_a_core_job_runs_with_no_world_registry(world, core_scripts):
    put_core_script(core_scripts)
    put_core_registry([job()])
    assert not (world / "config" / "tick-jobs.yaml").exists()
    jobs, problems = TICK.load_jobs()
    assert [j.name for j in jobs] == ["widget-sync"] and problems == []


def test_the_world_wins_a_name_both_registries_define(world, core_scripts):
    put_script(world, "world.py")
    put_core_script(core_scripts)
    put_registry(world, [job(script="world.py", interval_minutes=15)])
    put_core_registry([job(interval_minutes=99)])
    jobs, problems = TICK.load_jobs()
    assert problems == [] and len(jobs) == 1
    assert (jobs[0].script.name, jobs[0].interval_minutes) == ("world.py", 15.0)


def test_a_world_entry_switches_a_core_job_off_by_naming_it(world, core_scripts, spawns):
    put_script(world)
    put_core_script(core_scripts)
    put_registry(world, [job(enabled=False)])
    put_core_registry([job()])
    assert TICK.do_tick(tick_args()) == 0
    assert spawns == []


def test_the_problems_of_both_registries_are_reported_with_their_origin(world, core_scripts):
    put_script(world)
    put_core_script(core_scripts)
    put_registry(world, [job(name="from-world", bogus=1)])
    put_core_registry([job(name="from-core", bogus=1)])
    jobs, problems = TICK.load_jobs()
    assert jobs == [] and len(problems) == 2
    assert "from-world" in problems[0] and not problems[0].startswith("core registry")
    assert problems[1].startswith("core registry: ") and "from-core" in problems[1]


def test_a_tick_starts_a_core_job_through_the_same_gates(world, core_scripts, spawns, monkeypatch):
    put_core_script(core_scripts)
    put_core_registry([job(agents=["alpha"])])
    assert TICK.do_tick(tick_args()) == 0
    assert spawns == [("widget-sync", "test")]
    assert state_of("widget-sync")["last_start"] == iso(NOW)           # stamped before the spawn, as for any job
    assert TICK.do_tick(tick_args()) == 0
    assert spawns == [("widget-sync", "test")]                         # the interval gate holds
    monkeypatch.setenv("MIND_AGENT", "bravo")
    put_state("widget-sync")
    assert TICK.do_tick(tick_args()) == 0
    assert spawns == [("widget-sync", "test")]                         # and so does the agent gate


def test_a_core_job_is_found_and_run_by_name(core_scripts, tmp_path):
    marker = tmp_path / "ran"
    put_core_script(core_scripts, body="import pathlib\npathlib.Path(" + repr(str(marker)) + ").write_text('ran')\n")
    put_core_registry([job()])
    record = TICK.do_run("widget-sync", "test")
    assert record["verdict"] == "ok" and marker.read_text() == "ran"


def test_boxes_are_read_lower_cased_and_stripped_of_punctuation(world):
    assert parsed(world, boxes=["BOX-A", " box_c "]).boxes == ("boxa", "boxc")
    assert parsed(world).boxes is None


@pytest.mark.parametrize("over,box,force,want", [
    ({"boxes": ["box-a"]}, "box-a", False, (True, "due")),
    ({"boxes": ["box-a"]}, "BOXA", False, (True, "due")),                     # case and punctuation are not identity
    ({"boxes": ["box-a"]}, "box_a", False, (True, "due")),
    ({"boxes": ["box-a", "box-b"]}, "box-b", False, (True, "due")),
    ({"boxes": ["box-a"]}, "box-b", False, (False, "other-box")),
    ({"boxes": ["box-a"]}, "box-b", True, (False, "other-box")),               # --force skips the interval, never this gate
    ({"boxes": ["box-a"]}, "box-a0", False, (False, "other-box")),             # a longer name is another box
    ({"boxes": ["box-a"]}, "", False, (False, "not-applicable-unknown-box")),  # a box nobody can name runs nothing pinned
    ({"boxes": ["box-a"]}, "--", False, (False, "not-applicable-unknown-box")),
    ({}, "", False, (True, "due")),                                            # no pin: any box, named or not
    ({}, "box-b", False, (True, "due")),
    ({"boxes": ["box-a"], "enabled": False}, "box-b", False, (False, "disabled")),      # the cheapest gate answers first
    ({"boxes": ["box-a"], "agents": ["bravo"]}, "box-b", False, (False, "other-agent")),
])
def test_decide_box_gate(world, over, box, force, want):
    assert TICK.decide(parsed(world, **over), {}, "alpha", NOW, force, box) == want


def test_a_pinned_job_spawns_only_on_its_box(world, spawns, monkeypatch):
    put_script(world)
    put_registry(world, [job(boxes=["box-a"])])
    monkeypatch.setattr(TICK, "_this_box", lambda: "box-b")
    assert TICK.do_tick(tick_args()) == 0
    assert spawns == [] and state_of("widget-sync") == {}                 # a stand-down stamps nothing
    monkeypatch.setattr(TICK, "_this_box", lambda: "BOX-A")
    assert TICK.do_tick(tick_args()) == 0
    assert spawns == [("widget-sync", "test")]


def test_the_box_is_asked_only_when_a_job_is_pinned(world, spawns, monkeypatch):
    def refuse():
        raise AssertionError("_this_box was called with no pinned job")

    put_script(world)
    put_registry(world, [job()])
    monkeypatch.setattr(TICK, "_this_box", refuse)
    assert TICK.do_tick(tick_args()) == 0
    assert spawns == [("widget-sync", "test")]


@pytest.mark.parametrize("over,platform,force,want", [
    ({"platforms": ["linux"]}, "linux", False, (True, "due")),
    ({"platforms": ["LINUX"]}, "linux", False, (True, "due")),                    # case is not identity
    ({"platforms": ["linux"]}, "win32", False, (False, "other-platform")),        # the  stand-down
    ({"platforms": ["linux"]}, "win32", True, (False, "other-platform")),         # --force skips the interval, never this gate
    ({"platforms": ["linux"]}, "darwin", False, (False, "other-platform")),
    ({"platforms": ["linux", "darwin"]}, "darwin", False, (True, "due")),
    ({"platforms": ["linux"], "boxes": ["box-a"]}, "win32", False, (False, "other-platform")),   # the platform gate answers before the box gate
    ({"platforms": ["linux"], "enabled": False}, "win32", False, (False, "disabled")),           # the cheapest gate answers first
])
def test_decide_platform_gate(world, over, platform, force, want):
    assert TICK.decide(parsed(world, **over), {}, "alpha", NOW, force, "box-a", platform) == want


def test_platforms_are_read_lower_cased_and_a_missing_one_is_none(world):
    assert parsed(world, platforms=[" Linux ", "WIN32"]).platforms == ("linux", "win32")
    assert parsed(world).platforms is None


def test_a_wrong_platforms_value_is_named(world):
    put_script(world)
    jobs, problems = TICK.parse_jobs({"jobs": [job(platforms=["plan9"])]}, world / "scripts")
    assert jobs == [] and len(problems) == 1 and "platforms must be" in problems[0]


def test_a_job_pinned_to_a_platform_spawns_only_on_it(world, spawns, monkeypatch):
    put_script(world)
    put_registry(world, [job(platforms=["linux"])])
    monkeypatch.setattr(sys, "platform", "win32")
    assert TICK.do_tick(tick_args()) == 0
    assert spawns == [] and state_of("widget-sync") == {}                         # a stand-down stamps nothing
    monkeypatch.setattr(sys, "platform", "linux")
    assert TICK.do_tick(tick_args()) == 0
    assert spawns == [("widget-sync", "test")]


def test_status_names_the_platforms_a_job_is_pinned_to(world, capsys):
    put_script(world)
    put_registry(world, [job(platforms=["linux"])])
    assert TICK.do_status(True) == 0
    assert json.loads(capsys.readouterr().out)["jobs"][0]["platforms"] == ["linux"]
    assert TICK.do_status(False) == 0
    assert "widget-sync: on every 15 min on linux;" in capsys.readouterr().out


def test_a_dry_run_names_the_box_decision(world, spawns, monkeypatch, capsys):
    put_script(world)
    put_registry(world, [job(boxes=["box-a"])])
    monkeypatch.setattr(TICK, "_this_box", lambda: "box-b")
    assert TICK.do_tick(tick_args(dry_run=True)) == 0
    assert json.loads(capsys.readouterr().out)["decisions"] == [{"job": "widget-sync", "due": False, "reason": "other-box"}]
    assert spawns == [] and state_of("widget-sync") == {}


def test_this_box_is_the_name_the_report_files_carry(monkeypatch):
    import types
    monkeypatch.setitem(sys.modules, "cold_snapshot", types.SimpleNamespace(box_name=lambda: "box-a"))
    assert TICK._this_box() == "box-a"


def test_a_box_that_cannot_be_named_is_empty_not_an_error(monkeypatch):
    import types

    def broken():
        raise RuntimeError("no name")

    monkeypatch.setitem(sys.modules, "cold_snapshot", types.SimpleNamespace(box_name=broken))
    assert TICK._this_box() == ""
    monkeypatch.setitem(sys.modules, "cold_snapshot", None)               # an import that fails
    assert TICK._this_box() == ""


def test_status_names_a_core_job_and_the_boxes_it_is_pinned_to(world, core_scripts, capsys):
    put_core_script(core_scripts)
    put_core_registry([job(boxes=["box-a"])])
    assert TICK.do_status(False) == 0
    assert "widget-sync: on every 15 min on boxa; last start None" in capsys.readouterr().out
    assert TICK.do_status(True) == 0
    assert json.loads(capsys.readouterr().out)["jobs"][0]["boxes"] == ["boxa"]


def test_the_shipped_core_registry_parses_clean_and_ships_the_weekly_sweep_off():
    path = SCRIPTS.parent / "config" / "core-tick-jobs.yaml"
    jobs, problems = TICK.parse_jobs(yaml.safe_load(path.read_text(encoding="utf-8")), SCRIPTS, "core/scripts")
    assert problems == []
    sweep = next(j for j in jobs if j.name == "repo-hygiene-sweep")
    assert sweep.script == (SCRIPTS / "repo-hygiene-sweep.sh").resolve()
    assert sweep.interval_minutes == 10080                                # one start in 7 days on a box, at most
    assert sweep.timeout_s >= 600
    assert not sweep.enabled and sweep.boxes is None                      # off until a world turns it on; names no box


def test_a_world_can_turn_the_shipped_sweep_on_for_one_box(world, monkeypatch):
    """The trial of  as a world configures it: the real framework registry plus one script-less world entry."""
    monkeypatch.setenv("WJT_CORE_REGISTRY", str(SCRIPTS.parent / "config" / "core-tick-jobs.yaml"))
    put_registry(world, [{"name": "repo-hygiene-sweep", "enabled": True, "boxes": ["box-a"]}])
    jobs, problems = TICK.load_jobs()
    jobs = [j for j in jobs if j.name == "repo-hygiene-sweep"]
    assert problems == [] and len(jobs) == 1
    sweep = jobs[0]
    assert sweep.script == (SCRIPTS / "repo-hygiene-sweep.sh").resolve() and sweep.interval_minutes == 10080
    assert TICK.decide(sweep, {}, "alpha", NOW, False, "BOX_A") == (True, "due")
    assert TICK.decide(sweep, {}, "alpha", NOW, False, "box-b") == (False, "other-box")
    assert TICK.decide(sweep, {}, "alpha", NOW, False, "") == (False, "not-applicable-unknown-box")


def test_the_per_box_snapshot_lane_ships_off_unpinned_and_a_world_entry_turns_it_on_everywhere(world, monkeypatch):
    """: a worker box has no close, so this job is the local lane's only scheduler there."""
    monkeypatch.setenv("WJT_CORE_REGISTRY", str(SCRIPTS.parent / "config" / "core-tick-jobs.yaml"))
    jobs, problems = TICK.load_jobs()
    shipped = next(j for j in jobs if j.name == "cold-snapshot-local-lane")
    assert problems == [] and shipped.script == (SCRIPTS / "cold-snapshot-tick.py").resolve()
    assert shipped.args == ("--tick", "--lane", "local")
    assert not shipped.enabled and shipped.boxes is None                  # off until a world turns it on; names no box

    put_registry(world, [{"name": "cold-snapshot-local-lane", "enabled": True}])
    jobs, problems = TICK.load_jobs()
    on = next(j for j in jobs if j.name == "cold-snapshot-local-lane")
    assert problems == [] and on.enabled and on.args == shipped.args
    assert TICK.decide(on, {}, "", NOW, False, "") == (True, "due")      # every box, with or without a bound agent


# ---------------------------------------------------- a world adjusts a framework job: no script, only what it changes ----
def test_a_world_entry_without_a_script_adjusts_the_framework_job(world, core_scripts):
    put_core_script(core_scripts)
    put_core_registry([job(enabled=False, interval_minutes=99)])
    put_registry(world, [{"name": "widget-sync", "enabled": True, "boxes": ["Box-A"]}])
    jobs, problems = TICK.load_jobs()
    assert problems == [] and len(jobs) == 1
    adjusted = jobs[0]
    assert adjusted.script == (core_scripts / "job.py").resolve()         # the framework's script, read under core/scripts
    assert (adjusted.interval_minutes, adjusted.enabled, adjusted.boxes) == (99.0, True, ("boxa",))


def test_a_script_less_entry_with_no_framework_job_behind_it_is_named(world):
    put_registry(world, [{"name": "widget-sync", "enabled": True}])
    jobs, problems = TICK.load_jobs()
    assert jobs == [] and problems == ["job 'widget-sync': script is missing"]


def test_a_bad_adjusting_entry_leaves_the_framework_job_as_shipped(world, core_scripts):
    put_core_script(core_scripts)
    put_core_registry([job(enabled=False)])
    put_registry(world, [{"name": "widget-sync", "enabled": True, "boxes": []}])
    jobs, problems = TICK.load_jobs()
    assert [(j.name, j.enabled, j.boxes) for j in jobs] == [("widget-sync", False, None)]    # off, not on everywhere
    assert len(problems) == 1 and problems[0].startswith("job 'widget-sync': boxes must be")


def test_an_adjusting_entry_switches_a_framework_job_off(world, core_scripts):
    put_core_script(core_scripts)
    put_core_registry([job()])
    put_registry(world, [{"name": "widget-sync", "enabled": False}])
    jobs, problems = TICK.load_jobs()
    assert problems == [] and [(j.name, j.enabled) for j in jobs] == [("widget-sync", False)]


def test_a_framework_job_a_world_pins_runs_only_on_its_box(world, core_scripts, spawns, monkeypatch):
    put_core_script(core_scripts)
    put_core_registry([job(enabled=False)])
    put_registry(world, [{"name": "widget-sync", "enabled": True, "boxes": ["box-a"]}])
    monkeypatch.setattr(TICK, "_this_box", lambda: "box-b")
    assert TICK.do_tick(tick_args()) == 0
    assert spawns == []
    monkeypatch.setattr(TICK, "_this_box", lambda: "box-a")
    assert TICK.do_tick(tick_args()) == 0
    assert spawns == [("widget-sync", "test")]
