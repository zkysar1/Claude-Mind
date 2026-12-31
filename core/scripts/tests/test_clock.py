"""test_clock.py - the core clock (core/scripts/clock.py, ).

One fire per scheduled slot across candidate boxes, the standby delay, takeover of a dead holder's slot, the
missed-fire check, and an installer that installs nothing unless a job names the box.
"""

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import clock  # noqa: E402
from _bash_helpers import BASH  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402

T0 = datetime(2026, 12, 22, 12, 0, 0)
MARK = ("import sys\n"
        "with open(sys.argv[1], 'a', encoding='utf-8') as fh:\n"
        "    fh.write('ran\\n')\n"
        "sys.exit(int(sys.argv[2]) if len(sys.argv) > 2 else 0)\n")
OTHERS_LINE = "0 3 * * * /usr/local/bin/nightly # someone else's line"


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = tmp_path / "world"
    (w / "scripts").mkdir(parents=True)
    (w / "conventions").mkdir()
    (w / "scripts" / "mark.py").write_text(MARK, encoding="utf-8")
    (tmp_path / "core-registry.yaml").write_text("jobs: []\n", encoding="utf-8")
    monkeypatch.setenv("CLOCK_CORE_REGISTRY", str(tmp_path / "core-registry.yaml"))
    monkeypatch.setenv("CLOCK_FIRE_DIR", str(tmp_path / "fires"))
    monkeypatch.setenv("CLOCK_STATE_DIR", str(tmp_path / "state" / "box-a"))
    return w


def register(world, tmp_path, **over):
    job = {"name": "widget-sync", "script": "mark.py", "args": [str(tmp_path / "ran.txt")],
           "slot": {"every_minutes": 60},
           "candidates": [{"box": "box-a"}, {"box": "box-b", "delay_minutes": 20}]}
    job.update(over)
    (world / "conventions" / "clock-jobs.yaml").write_text(json.dumps({"jobs": [job]}), encoding="utf-8")
    jobs, problems = clock.load_jobs(world_dir=world)
    assert problems == []
    return jobs


def tick_on(tmp_path, monkeypatch, jobs, box, now, leases):
    """One tick of box at now, each started run executed at once. Returns (decisions, run records)."""
    monkeypatch.setenv("CLOCK_STATE_DIR", str(tmp_path / "state" / box))
    started = []
    decisions = clock.tick(jobs, box, now, lambda *run: started.append(run))
    records = [clock.fire(next(j for j in jobs if j.name == name), datetime.strptime(sid, "%Y%m%dT%H%MZ"), b,
                          leases, clock=lambda: now) for name, sid, b in started]
    return decisions, records


def runs(tmp_path):
    f = tmp_path / "ran.txt"
    return len(f.read_text(encoding="utf-8").split()) if f.exists() else 0


def events(slot=T0):
    return [(r["event"], r["box"]) for r in clock.read_fires("widget-sync", slot)]


def test_slots_are_aligned_to_the_schedule_not_to_the_wake_time():
    assert clock.latest_slot(("every", 10), T0 + timedelta(minutes=7, seconds=30)) == T0
    assert clock.latest_slot(("every", 10), T0 + timedelta(minutes=10)) == T0 + timedelta(minutes=10)
    assert clock.latest_slot(("daily", 6, 30), T0) == datetime(2026, 12, 22, 6, 30)
    assert clock.latest_slot(("daily", 6, 30), datetime(2026, 12, 22, 6, 29)) == datetime(2026, 12, 21, 6, 30)
    assert clock.slot_id(T0) == "20261222T1200Z"


def test_a_bad_entry_is_named_and_a_bad_file_is_never_read_as_no_jobs(world, tmp_path):
    good = {"name": "ok-job", "script": "mark.py", "slot": {"daily_at": "06:30"}, "candidates": [{"box": "box-a"}]}
    bad = [dict(good, name="Bad Name"), dict(good, name="extra-key", colour="red"),
           dict(good, name="bad-slot", slot={"daily_at": 390}),
           dict(good, name="twice", candidates=[{"box": "box-a"}, {"box": "BOX_A"}]),
           dict(good, name="no-script", script="absent.py"), dict(good)]
    path = world / "conventions" / "clock-jobs.yaml"
    path.write_text(json.dumps({"jobs": [good] + bad}), encoding="utf-8")
    jobs, problems = clock.load_jobs(world_dir=world)
    assert [j.name for j in jobs] == ["ok-job"] and len(problems) == len(bad), problems
    path.write_text("jobs: [unclosed", encoding="utf-8")
    jobs, problems = clock.load_jobs(world_dir=world)
    assert jobs == [] and len(problems) == 1
    path.unlink()
    assert clock.load_jobs(world_dir=world) == ([], [])


def test_the_shipped_registry_is_empty():
    jobs, problems = clock.read_registry(SCRIPTS.parent / "config" / "clock-registry.yaml", SCRIPTS, "core/scripts")
    assert (jobs, problems) == ([], [])


def test_two_boxes_give_one_fire_and_one_refusal(world, tmp_path, monkeypatch):
    jobs = register(world, tmp_path)
    leases = clock.LocalLeases(tmp_path / "leases")
    tick_on(tmp_path, monkeypatch, jobs, "box-a", T0 + timedelta(seconds=30), leases)
    tick_on(tmp_path, monkeypatch, jobs, "box-b", T0 + timedelta(minutes=20, seconds=30), leases)
    assert runs(tmp_path) == 1
    assert events() == [("fire", "box-a"), ("refused", "box-b")]


def test_a_standby_runs_the_slot_only_after_its_delay(world, tmp_path, monkeypatch):
    jobs = register(world, tmp_path, catch_up_minutes=5)
    leases = clock.LocalLeases(tmp_path / "leases")
    early, _ = tick_on(tmp_path, monkeypatch, jobs, "box-b", T0 + timedelta(minutes=5), leases)
    assert [what for _, sid, what in early if sid == clock.slot_id(T0)] == []
    due, records = tick_on(tmp_path, monkeypatch, jobs, "box-b", T0 + timedelta(minutes=20, seconds=30), leases)
    assert due == [("widget-sync", clock.slot_id(T0), "started")]
    assert records[0]["event"] == "fire" and records[0]["delay_minutes"] == 20 and runs(tmp_path) == 1


def test_a_dead_holders_slot_is_taken_over_when_its_lease_expires(world, tmp_path, monkeypatch):
    jobs = register(world, tmp_path, timeout_s=60,
                    candidates=[{"box": "box-a"}, {"box": "box-b", "delay_minutes": 2}])
    leases = clock.LocalLeases(tmp_path / "leases")
    leases.claim(clock.lease_name(jobs[0], T0), "box-a", 360, T0)          # box-a claimed, then died
    _, records = tick_on(tmp_path, monkeypatch, jobs, "box-b", T0 + timedelta(minutes=2, seconds=30), leases)
    assert records[0]["event"] == "refused" and records[0]["holder"] == "box-a" and runs(tmp_path) == 0
    waiting, _ = tick_on(tmp_path, monkeypatch, jobs, "box-b", T0 + timedelta(minutes=3), leases)
    assert waiting[0][2] == "waiting"
    _, records = tick_on(tmp_path, monkeypatch, jobs, "box-b", T0 + timedelta(minutes=6, seconds=30), leases)
    assert records[0]["event"] == "fire" and records[0]["stolen_from"] == "box-a" and runs(tmp_path) == 1


def test_a_finished_slot_is_never_run_again(world, tmp_path, monkeypatch):
    jobs = register(world, tmp_path)
    leases = clock.LocalLeases(tmp_path / "leases")
    tick_on(tmp_path, monkeypatch, jobs, "box-a", T0 + timedelta(seconds=30), leases)
    later = leases.claim(clock.lease_name(jobs[0], T0), "box-c", 360, T0 + timedelta(hours=2))
    assert not later.won and later.holder == "box-a"
    assert leases.claim(clock.lease_name(jobs[0], T0), "box-a", 360, T0 + timedelta(days=6)).won is False


def test_a_slot_past_the_catch_up_window_is_skipped_once(world, tmp_path, monkeypatch):
    jobs = register(world, tmp_path, catch_up_minutes=5)
    leases = clock.LocalLeases(tmp_path / "leases")
    first, _ = tick_on(tmp_path, monkeypatch, jobs, "box-a", T0 + timedelta(minutes=10), leases)
    second, _ = tick_on(tmp_path, monkeypatch, jobs, "box-a", T0 + timedelta(minutes=11), leases)
    assert [first[0][2], second[0][2]] == ["too-late", "done"]
    assert events() == [("skip", "box-a")] and runs(tmp_path) == 0


def test_a_new_job_neither_runs_nor_judges_a_slot_before_its_first(world, tmp_path, monkeypatch):
    leases = clock.LocalLeases(tmp_path / "leases")
    jobs = register(world, tmp_path, slot={"daily_at": "12:00"}, first_slot="2026-12-22T12:00", catch_up_minutes=720)
    before = T0 - timedelta(minutes=1)
    decisions, _ = tick_on(tmp_path, monkeypatch, jobs, "box-a", before, leases)
    assert decisions == [("widget-sync", "20261221T1200Z", "not-yet")] and runs(tmp_path) == 0
    # 20 minutes standby delay + 30 minutes alert_after_minutes: from 12:50 on the first slot itself is judged
    assert clock.check(jobs, leases, T0 + timedelta(minutes=49)) == []
    missed = clock.check(jobs, leases, T0 + timedelta(minutes=50))
    assert [(r["slot"], r["verdict"]) for r in missed] == [("20261222T1200Z", "MISSED")]
    decisions, records = tick_on(tmp_path, monkeypatch, jobs, "box-a", T0, leases)
    assert decisions == [("widget-sync", "20261222T1200Z", "started")] and runs(tmp_path) == 1


def test_without_a_first_slot_the_last_slot_counts_at_once(world, tmp_path, monkeypatch):
    leases = clock.LocalLeases(tmp_path / "leases")
    jobs = register(world, tmp_path, slot={"daily_at": "12:00"})
    assert [r["verdict"] for r in clock.check(jobs, leases, T0 - timedelta(minutes=1))] == ["MISSED"]
    assert tick_on(tmp_path, monkeypatch, jobs, "box-a", T0, leases)[0][0][2] == "started"


@pytest.mark.parametrize("text", ["2026-12-22T12:00", "2026-12-22T12:00:00", "2026-12-22T12:00:00Z", '"2026-12-22 12:00"'])
def test_a_first_slot_is_read_the_way_people_write_it(world, text):
    (world / "conventions" / "clock-jobs.yaml").write_text(
        "jobs:\n  - {name: a, script: mark.py, slot: {every_minutes: 60}, candidates: [{box: box-a}], "
        f"first_slot: {text}}}\n", encoding="utf-8")
    jobs, problems = clock.load_jobs(world_dir=world)
    assert problems == [] and jobs[0].first_slot == T0


@pytest.mark.parametrize("value", ["soon", "", None, 5, "12:00"])
def test_a_first_slot_that_is_no_time_is_refused(world, value):
    (world / "conventions" / "clock-jobs.yaml").write_text(json.dumps({"jobs": [
        {"name": "a", "script": "mark.py", "slot": {"every_minutes": 60}, "candidates": [{"box": "box-a"}],
         "first_slot": value}]}), encoding="utf-8")
    jobs, problems = clock.load_jobs(world_dir=world)
    assert jobs == [] and "first_slot must be a UTC time" in problems[0]


def test_an_unmet_requirement_skips_and_says_why_once(world, tmp_path, monkeypatch):
    jobs = register(world, tmp_path, box_requires=["command:no-such-command-xyz"])
    leases = clock.LocalLeases(tmp_path / "leases")
    for minute in (1, 2):
        decisions, _ = tick_on(tmp_path, monkeypatch, jobs, "box-a", T0 + timedelta(minutes=minute), leases)
        assert decisions[0][2] == "requires"
    rows = clock.read_fires("widget-sync", T0)
    assert [r["event"] for r in rows] == ["skip"] and rows[0]["unmet"] == ["command:no-such-command-xyz"]


def test_a_lease_error_is_logged_once_and_retried(world, tmp_path, monkeypatch):
    jobs = register(world, tmp_path)

    class Broken:
        def claim(self, *a, **k):
            raise OSError("store down")

    for minute in (1, 2, 4):
        tick_on(tmp_path, monkeypatch, jobs, "box-a", T0 + timedelta(minutes=minute, seconds=30), Broken())
    assert [r["event"] for r in clock.read_fires("widget-sync", T0)] == ["error"] and runs(tmp_path) == 0
    local = (tmp_path / "state" / "box-a" / "fires.jsonl").read_text(encoding="utf-8")
    assert local.count('"event":"error"') == 1


def test_a_job_for_several_boxes_never_fires_on_a_one_box_lease_store(world, tmp_path, monkeypatch):
    leases = clock.LocalLeases(tmp_path / "leases", one_box=True)
    tick_on(tmp_path, monkeypatch, register(world, tmp_path), "box-a", T0 + timedelta(seconds=30), leases)
    rows = clock.read_fires("widget-sync", T0)
    assert [r["event"] for r in rows] == ["error"] and "cross-box" in rows[0]["reason"] and runs(tmp_path) == 0
    solo = register(world, tmp_path, name="solo-job", candidates=[{"box": "box-a"}])
    tick_on(tmp_path, monkeypatch, solo, "box-a", T0 + timedelta(seconds=30), leases)
    assert runs(tmp_path) == 1


def test_a_held_lock_file_waits_and_a_stale_one_is_cleared(tmp_path):
    leases = clock.LocalLeases(tmp_path / "leases")
    lock = tmp_path / "leases" / "clock" / "j" / "s.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("", encoding="utf-8")
    claim = leases.claim("clock/j/s", "box-a", 60, T0)
    assert not claim.won and claim.holder is None and lock.exists()
    os.utime(lock, (time.time() - 120, time.time() - 120))
    assert not leases.claim("clock/j/s", "box-a", 60, T0).won and not lock.exists()
    assert leases.claim("clock/j/s", "box-a", 60, T0).won


def test_a_long_run_never_overwrites_a_newer_slots_state(world, tmp_path):
    jobs = register(world, tmp_path)
    path = clock.state_dir() / "widget-sync.json"
    newer = {"slot": clock.slot_id(T0 + timedelta(hours=1)), "running_since": "2026-12-22T13:00:05"}
    clock.wjt.save_state(path, newer)
    clock.fire(jobs[0], T0, "box-a", clock.LocalLeases(tmp_path / "leases"), clock=lambda: T0 + timedelta(minutes=59))
    assert clock.wjt.load_state(path) == newer and runs(tmp_path) == 1


def test_the_conditional_write_store_gives_one_fire_and_takes_over_a_dead_one(world, tmp_path, monkeypatch):
    pytest.importorskip("botocore")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from s3_lease_store import S3LeaseStore
    from test_s3_lease_store import _FakeS3

    jobs = register(world, tmp_path, timeout_s=60)
    store = S3LeaseStore(s3=_FakeS3(), bucket="b", env_prefix="env")
    leases = clock.StoreLeases(store)
    tick_on(tmp_path, monkeypatch, jobs, "box-a", T0 + timedelta(seconds=30), leases)
    tick_on(tmp_path, monkeypatch, jobs, "box-b", T0 + timedelta(minutes=20, seconds=30), leases)
    assert runs(tmp_path) == 1 and events() == [("fire", "box-a"), ("refused", "box-b")]
    assert store.list_runner_claims(now=T0 + timedelta(minutes=30)) == []
    dead = leases.claim("clock/j/dead", "box-a", 60, T0)
    assert dead.won and leases.claim("clock/j/dead", "box-b", 60, T0 + timedelta(seconds=30)).holder == "box-a"
    assert leases.claim("clock/j/dead", "box-b", 60, T0 + timedelta(minutes=2)).stolen_from == "box-a"
    handle = leases.claim("clock/j/released", "box-a", 60, T0).handle
    store.release(handle, now=T0)
    spent = leases.claim("clock/j/released", "box-b", 60, T0 + timedelta(hours=1))
    assert not spent.won and spent.holder == "box-a" and spent.until is None


def test_the_check_reports_missed_running_and_a_finished_slot_with_no_line(world, tmp_path):
    jobs = register(world, tmp_path)
    leases = clock.LocalLeases(tmp_path / "leases")
    name = clock.lease_name(jobs[0], T0)
    judged = T0 + timedelta(minutes=51)          # past the last candidate's 20 min delay and the 30 min alert window
    verdict = lambda: clock.check(jobs, leases, judged)[0]["verdict"]
    assert verdict() == "MISSED"
    leases.claim(name, "box-b", 900, T0 + timedelta(minutes=50))
    assert verdict() == "RUNNING"
    leases.mark_done(name, 7 * 86400, T0 + timedelta(minutes=50))
    assert verdict() == "UNLOGGED"


@pytest.mark.parametrize("code, expected", [(0, "OK"), (1, "FAILED")])
def test_the_check_reads_the_outcome_from_the_fire_log(world, tmp_path, monkeypatch, code, expected):
    jobs = register(world, tmp_path, args=[str(tmp_path / "ran.txt"), str(code)])
    leases = clock.LocalLeases(tmp_path / "leases")
    tick_on(tmp_path, monkeypatch, jobs, "box-a", T0 + timedelta(seconds=30), leases)
    assert clock.check(jobs, leases, T0 + timedelta(minutes=51))[0]["verdict"] == expected


# --- the shell surfaces, against a fake crontab and a temporary world ----------------------------------------
def shim_env(world, tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    shim = bin_dir / "crontab"
    shim.write_bytes(b'#!/usr/bin/env bash\n'
                     b'if [ "$1" = "-l" ]; then\n'
                     b'  [ -n "${FAKE_CRONTAB_BROKEN:-}" ] && { echo "permission denied" >&2; exit 1; }\n'
                     b'  [ -f "$FAKE_CRONTAB" ] && { cat "$FAKE_CRONTAB"; exit 0; }\n'
                     b'  echo "no crontab for test" >&2; exit 1\n'
                     b'fi\n'
                     b'[ "$1" = "-" ] && { cat > "$FAKE_CRONTAB"; exit 0; }\n'
                     b'exit 2\n')
    shim.chmod(0o755)
    return dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ["PATH"], MIND_WORLD=str(world),
                MIND_AGENT="test-agent", STORAGE_BACKEND="local",
                FAKE_CRONTAB=(tmp_path / "crontab.txt").as_posix(),
                CLOCK_STATE_DIR=(tmp_path / "state" / "box-a").as_posix(),
                # --uninstall also removes this checkout's systemd units: on a box whose real clock is a systemd
                # timer, a test run took that timer away (2026-12-25).
                CLOCK_SYSTEMD_DIR=(tmp_path / "no-units").as_posix(), CLOCK_SYSTEMCTL_CMD="no-such-systemctl-command")


def script(name, env, *args):
    return subprocess.run(bash_cmd(str(SCRIPTS / name), *args), env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=900)


def test_the_installer_installs_nothing_unless_a_job_names_the_box(world, tmp_path):
    env = shim_env(world, tmp_path)
    r = script("clock-install.sh", env, "--agent", "test-agent", "--box", "box-a")
    assert r.returncode == 0 and "nothing installed" in r.stdout, r.stdout + r.stderr
    register(world, tmp_path)
    r = script("clock-install.sh", env, "--agent", "test-agent", "--box", "box-z")
    assert r.returncode == 0 and "nothing installed" in r.stdout, r.stdout + r.stderr
    assert not (tmp_path / "crontab.txt").exists()


def test_the_installer_adds_one_line_keeps_the_rest_and_removes_only_its_own(world, tmp_path):
    env = shim_env(world, tmp_path)
    register(world, tmp_path)
    tab = tmp_path / "crontab.txt"
    tab.write_bytes((OTHERS_LINE + "\n").encode())
    r = script("clock-install.sh", env, "--agent", "test-agent", "--box", "box-a", "--dry-run")
    assert r.returncode == 0 and "clock-tick.sh" in r.stdout and "--box box-a" in r.stdout, r.stdout + r.stderr
    assert tab.read_text(encoding="utf-8").splitlines() == [OTHERS_LINE]
    for _ in range(2):                  # a second install replaces its own line, never adds a second one
        r = script("clock-install.sh", env, "--agent", "test-agent", "--box", "box-a")
        assert r.returncode == 0 and "installed" in r.stdout, r.stdout + r.stderr
    lines = tab.read_text(encoding="utf-8").splitlines()
    assert lines[0] == OTHERS_LINE and len(lines) == 2 and "clock-tick.sh" in lines[1]
    assert list((tmp_path / "state" / "box-a").glob("crontab.before-*"))
    r = script("clock-install.sh", env, "--uninstall")
    assert r.returncode == 0 and tab.read_text(encoding="utf-8").splitlines() == [OTHERS_LINE], r.stdout + r.stderr


def test_the_installed_line_is_short_enough_for_cron_and_runs_the_tick(world, tmp_path):
    # cron takes at most 998 characters of a command, so PATH travels in a file the line sources.
    register(world, tmp_path, slot={"every_minutes": 10080}, candidates=[{"box": "box-a"}],
             catch_up_minutes=10080)
    env = shim_env(world, tmp_path)
    env["PATH"] = os.pathsep.join([env["PATH"]] + [str(tmp_path / f"unused-{i:03d}") for i in range(40)])
    r = script("clock-install.sh", env, "--agent", "test-agent", "--box", "box-a")
    assert r.returncode == 0 and "installed" in r.stdout, r.stdout + r.stderr
    line = (tmp_path / "crontab.txt").read_text(encoding="utf-8").splitlines()[-1]
    assert len(line) <= 998 and "unused-039" not in line, line
    assert "unused-039" in (tmp_path / "state" / "box-a" / "tick-env.sh").read_text(encoding="utf-8")
    # Run the line's command as cron would, with no PATH of its own.
    r = subprocess.run([BASH, "-c", line.split(" ", 5)[5]], env=dict(env, PATH=""), capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=900)
    assert r.returncode == 0, r.stdout + r.stderr
    deadline = time.time() + 180
    while time.time() < deadline and not any((tmp_path / "fires").glob("clock-fires-widget-sync-*.jsonl")):
        time.sleep(1)
    assert runs(tmp_path) == 1, (tmp_path / "state" / "box-a" / "tick.log").read_text(encoding="utf-8")


def test_the_installer_changes_nothing_when_the_crontab_cannot_be_read(world, tmp_path):
    env = dict(shim_env(world, tmp_path), FAKE_CRONTAB_BROKEN="1")
    register(world, tmp_path)
    tab = tmp_path / "crontab.txt"
    tab.write_bytes((OTHERS_LINE + "\n").encode())
    r = script("clock-install.sh", env, "--agent", "test-agent", "--box", "box-a")
    assert r.returncode == 1 and tab.read_text(encoding="utf-8").splitlines() == [OTHERS_LINE], r.stdout + r.stderr


def test_the_tick_script_starts_a_due_job_that_runs_and_is_recorded(world, tmp_path):
    register(world, tmp_path, slot={"every_minutes": 10080}, candidates=[{"box": "box-a"}],
             catch_up_minutes=10080)
    env = shim_env(world, tmp_path)
    r = script("clock-tick.sh", env, "--box", "box-a")
    assert r.returncode == 0 and "started" in r.stdout, r.stdout + r.stderr
    deadline = time.time() + 180
    log_dir = tmp_path / "fires"
    while time.time() < deadline and not any(log_dir.glob("clock-fires-widget-sync-*.jsonl")):
        time.sleep(1)
    rows = [json.loads(x) for f in log_dir.glob("*.jsonl") for x in f.read_text(encoding="utf-8").splitlines()]
    assert [(x["event"], x["verdict"]) for x in rows] == [("fire", "ok")] and runs(tmp_path) == 1
    checked = subprocess.run([sys.executable, str(SCRIPTS / "clock.py"), "check"], env=env, capture_output=True,
                             text=True, timeout=600)
    assert checked.returncode == 0 and "OK widget-sync" in checked.stdout, checked.stdout + checked.stderr


# --- the systemd carrier, against a fake systemctl: the box without cron --------------------------------------
def systemd_env(world, tmp_path, crontab_cmd="no-such-crontab-command"):
    env = shim_env(world, tmp_path)
    fake = tmp_path / "bin" / "fake-systemctl"
    fake.write_bytes(b'#!/usr/bin/env bash\n'
                     b'echo "$*" >> "$FAKE_SYSTEMCTL_LOG"\n'
                     b'case "$1" in\n'
                     b'  enable) : > "$FAKE_SYSTEMCTL_LOG.on" ;;\n'
                     b'  disable) rm -f "$FAKE_SYSTEMCTL_LOG.on" ;;\n'
                     b'  is-enabled) [ -f "$FAKE_SYSTEMCTL_LOG.on" ] || exit 3 ;;\n'
                     b'  is-active) [ -z "${FAKE_SYSTEMCTL_INACTIVE:-}" ] && [ -f "$FAKE_SYSTEMCTL_LOG.on" ] || exit 3 ;;\n'
                     b'esac\n'
                     b'exit 0\n')
    fake.chmod(0o755)
    units = tmp_path / "units"
    units.mkdir()
    env.update(CLOCK_SYSTEMCTL_CMD=fake.as_posix(), CLOCK_SYSTEMD_DIR=units.as_posix(),
               CLOCK_CRONTAB_CMD=crontab_cmd, FAKE_SYSTEMCTL_LOG=(tmp_path / "systemctl.log").as_posix())
    return env, units


def systemctl_calls(tmp_path):
    log = tmp_path / "systemctl.log"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def install(env, *args):
    return script("clock-install.sh", env, "--agent", "test-agent", "--box", "box-a", *args)


def test_a_box_without_cron_gets_a_systemd_timer_that_runs_the_tick(world, tmp_path):
    register(world, tmp_path, slot={"every_minutes": 10080}, candidates=[{"box": "box-a"}],
             catch_up_minutes=10080)
    env, units = systemd_env(world, tmp_path)
    r = install(env)
    assert r.returncode == 0 and "installed systemd timer" in r.stdout, r.stdout + r.stderr
    [timer] = units.glob("core-clock-*.timer")
    [service] = units.glob("core-clock-*.service")
    assert timer.stem == service.stem
    text = timer.read_text(encoding="utf-8")
    assert "OnCalendar=*-*-* *:*:00" in text and "Persistent=true" in text and "WantedBy=timers.target" in text
    run = tmp_path / "state" / "box-a" / "tick-run.sh"
    assert f'ExecStart=/usr/bin/env bash "{run.as_posix()}"' in service.read_text(encoding="utf-8")
    assert systemctl_calls(tmp_path)[:2] == ["daemon-reload", f"enable --now {timer.name}"]
    assert not (tmp_path / "crontab.txt").exists()
    assert "\nKillMode=process\n" in service.read_text(encoding="utf-8")     # the detached runs must outlive the tick
    env_text = (tmp_path / "state" / "box-a" / "tick-env.sh").read_text(encoding="utf-8")
    assert "export HOME=" in env_text and "export TZ=UTC\n" in env_text
    # Run the unit's script as systemd would, with no PATH of the installing shell.
    r = subprocess.run([BASH, run.as_posix()], env=dict(env, PATH=""), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=900)
    assert r.returncode == 0, r.stdout + r.stderr
    deadline = time.time() + 180
    while time.time() < deadline and not any((tmp_path / "fires").glob("clock-fires-widget-sync-*.jsonl")):
        time.sleep(1)
    assert runs(tmp_path) == 1, r.stdout + r.stderr


def test_one_checkout_never_holds_both_carriers_and_uninstall_removes_the_units(world, tmp_path):
    register(world, tmp_path)
    env, units = systemd_env(world, tmp_path, crontab_cmd="crontab")
    r = install(env)                                        # the box has cron, so cron is the default
    assert r.returncode == 0 and "installed, every minute" in r.stdout, r.stdout + r.stderr
    r = install(env, "--carrier", "systemd")
    assert r.returncode == 1 and "already has a cron clock line" in r.stderr, r.stdout + r.stderr
    assert not list(units.iterdir())
    assert install(env, "--uninstall").returncode == 0
    r = install(env, "--carrier", "systemd")
    assert r.returncode == 0, r.stdout + r.stderr
    [timer] = units.glob("*.timer")
    r = install(env)
    assert r.returncode == 1 and "already has a systemd clock timer" in r.stderr, r.stdout + r.stderr
    r = install(env, "--uninstall")
    assert r.returncode == 0 and "removed the systemd timer" in r.stdout, r.stdout + r.stderr
    assert not list(units.iterdir()) and f"disable --now {timer.name}" in systemctl_calls(tmp_path)


def test_another_checkouts_cron_line_is_not_taken_for_ours(world, tmp_path):
    register(world, tmp_path)
    env, units = systemd_env(world, tmp_path, crontab_cmd="crontab")
    tab = tmp_path / "crontab.txt"
    assert install(env).returncode == 0
    marker = tab.read_text(encoding="utf-8").splitlines()[-1].split("# core-clock:", 1)[1]
    assert install(env, "--uninstall").returncode == 0
    other = f"0 3 * * * /bin/true # core-clock:{marker}-2"
    tab.write_bytes((other + "\n").encode())
    r = install(env, "--carrier", "systemd")
    assert r.returncode == 0, r.stdout + r.stderr
    assert tab.read_text(encoding="utf-8").splitlines() == [other] and list(units.glob("*.timer"))


def test_a_timer_that_does_not_start_is_a_failed_install(world, tmp_path):
    register(world, tmp_path)
    env, _ = systemd_env(world, tmp_path)
    r = install(dict(env, FAKE_SYSTEMCTL_INACTIVE="1"))
    assert r.returncode == 1 and "not enabled and active" in r.stderr, r.stdout + r.stderr


def test_a_systemd_dry_run_writes_nothing(world, tmp_path):
    register(world, tmp_path)
    env, units = systemd_env(world, tmp_path)
    r = install(env, "--dry-run")
    assert r.returncode == 0 and "OnCalendar=" in r.stdout and "ExecStart=" in r.stdout, r.stdout + r.stderr
    assert not list(units.iterdir()) and systemctl_calls(tmp_path) == []


@pytest.mark.parametrize("case, message", [("unit-dir-not-writable", "cannot write"),
                                           ("no-carrier", "neither crontab nor systemctl")])
def test_a_systemd_install_that_cannot_work_changes_nothing(world, tmp_path, case, message):
    register(world, tmp_path)
    env, units = systemd_env(world, tmp_path)
    if case == "unit-dir-not-writable":
        (tmp_path / "a-file").write_text("", encoding="utf-8")
        env["CLOCK_SYSTEMD_DIR"] = (tmp_path / "a-file").as_posix()
    else:
        env["CLOCK_SYSTEMCTL_CMD"] = "no-such-systemctl-command"
    r = install(env)
    assert r.returncode == 1 and message in r.stderr, r.stdout + r.stderr
    assert not list(units.iterdir()) and systemctl_calls(tmp_path) == []
