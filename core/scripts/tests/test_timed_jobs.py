"""timed_jobs.py: what a machine's reading holds, and what the judge says about it."""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
import timed_jobs as tj  # noqa: E402

NOW = dt.datetime(2030, 1, 10, 12, 0, 0)


class Fake:
    """Stands in for subprocess: the first pattern found in the command line answers. A list of answers is used up in
    order, its last one stays."""

    def __init__(self, *answers):
        self.answers, self.seen = list(answers), []

    def __call__(self, argv, timeout=40, stdin=None, owner=None):
        line = " ".join(argv)
        self.seen.append(line)
        for pattern, got in self.answers:
            if pattern in line:
                if isinstance(got, list):
                    got = got.pop(0) if len(got) > 1 else got[0]
                return got
        return 127, ""


@pytest.fixture
def box(tmp_path):
    """The folders a reading looks into, all empty."""
    roots = {"spool": tmp_path / "spool", "etc": tmp_path / "etc", "homes": tmp_path / "home",
             "root_home": tmp_path / "root", "wsl_host": tmp_path / "no-windows"}
    for name in ("spool", "etc", "homes", "root_home"):
        roots[name].mkdir()
    return {k: str(v) for k, v in roots.items()}


def crontab(box, text, owner="alice"):
    Path(box["spool"], owner).write_text(text)


def jobs_of(got):
    return {j["name"]: j for j in got["jobs"]}


def git_repo(path: Path, name: str, text: str) -> Path:
    path.mkdir(parents=True)
    (path / name).write_text(text)
    git(path, "init", "-q")
    commit(path, name)
    return path / name


def git(path: Path, *argv) -> None:
    subprocess.run(["git", "-C", str(path), "-c", "user.name=x", "-c", "user.email=x@example.org", *argv], check=True,
                   capture_output=True)


def commit(path: Path, name: str) -> None:
    git(path, "add", name)
    git(path, "commit", "-q", "-m", "x")


# ------------------------------------------------------------------------------------------- crontabs ------
def test_a_crontab_line_is_a_job_and_comments_and_settings_are_not(box, tmp_path):
    script = tmp_path / "sync.sh"
    script.write_text("#!/bin/sh\n")
    crontab(box, f"#0 1 * * * /opt/old.sh\nPATH=/usr/bin\nMAILTO = a b c d e /opt/f.sh\n\n"
                 f"*/20 * * * * {script} >> /var/log/x.log 2>&1\n")
    got = tj.read(roots=box, run=Fake())
    assert [j["name"] for j in got["jobs"]] == ["sync.sh"]
    job = got["jobs"][0]
    assert (job["kind"], job["when"], job["owner"], job["last"]) == ("cron", "*/20 * * * *", "alice", "unknown")
    assert job["scripts"] == [{"path": str(script), "state": "outside",
                               "sha256": hashlib.sha256(b"#!/bin/sh\n").hexdigest()}]
    assert got["parts"]["cron"] == "ok"


def test_the_last_script_names_the_job_and_all_of_them_are_kept(box):
    crontab(box, "0 3 * * * cd /srv/tree && . lib/env.sh && python3 tools/reclaim.py --all  # was old.sh\n")
    job = tj.read(roots=box, run=Fake())["jobs"][0]
    assert job["name"] == "reclaim.py" and job["names"] == ["env.sh", "reclaim.py"]


def test_a_line_that_runs_a_program_takes_its_first_word(box):
    crontab(box, "@reboot /usr/bin/true --quiet\n")
    job = tj.read(roots=box, run=Fake())["jobs"][0]
    assert (job["name"], job["when"], job["scripts"]) == ("/usr/bin/true", "@reboot", [])


def test_a_relative_script_is_looked_up_from_the_folder_the_line_changes_to(box, tmp_path):
    (tmp_path / "tree").mkdir()
    (tmp_path / "tree" / "tick.sh").write_text("x")
    crontab(box, f"* * * * * cd {tmp_path}/tree && bash ./tick.sh\n")
    assert tj.read(roots=box, run=Fake())["jobs"][0]["scripts"][0]["state"] == "outside"


def test_a_cron_file_of_a_package_is_not_ours_and_another_one_is(box):
    cron_d = Path(box["etc"], "cron.d")
    cron_d.mkdir()
    (cron_d / "packaged").write_text("1 1 * * * root /opt/p/packaged.sh\n")
    (cron_d / "by-hand").write_text("2 2 * * * bob /usr/bin/true --quiet\n")
    fake = Fake(("dpkg-query -S " + str(cron_d / "packaged"), (0, "p")), ("dpkg-query", (1, "")))
    got = tj.read(roots=box, run=fake)["jobs"]
    assert [(j["name"], j["when"]) for j in got] == [("/usr/bin/true", "2 2 * * *")]


def test_a_script_laid_into_cron_daily_is_a_job(box):
    daily = Path(box["etc"], "cron.daily")
    daily.mkdir()
    for name in ("tidy", "logrotate"):
        (daily / name).write_text("#!/bin/sh\n")
    got = jobs_of(tj.read(roots=box, run=Fake(("logrotate", (0, "logrotate")), ("dpkg-query", (1, "")))))
    assert list(got) == ["tidy"]
    assert got["tidy"]["when"] == "daily" and got["tidy"]["scripts"][0]["state"] == "outside"


def test_a_line_is_looked_up_from_the_home_of_the_one_it_runs_as(box, tmp_path, monkeypatch):
    monkeypatch.setattr(tj, "_home", lambda user: str(tmp_path / "of" / user))
    for user in ("alice", "bob"):
        (tmp_path / "of" / user / "bin").mkdir(parents=True)
        (tmp_path / "of" / user / "bin" / "a.sh").write_text(user)
    crontab(box, "1 1 * * * ~/bin/a.sh\n2 1 * * * bin/a.sh\n3 1 * * * cd bin && ./a.sh\n4 1 * * * $HOME/bin/a.sh\n"
                 "5 1 * * * bash '${HOME}/bin/a.sh'\n")
    Path(box["etc"], "crontab").write_text("6 1 * * * bob ~/bin/a.sh\n")
    got = tj.read(roots=box, run=Fake(("dpkg-query", (1, ""))))["jobs"]
    of = {u: hashlib.sha256(u.encode()).hexdigest() for u in ("alice", "bob")}
    assert [j["scripts"][0].get("sha256") for j in got] == [of["alice"]] * 5 + [of["bob"]]


def test_the_home_of_a_user():
    pwd = pytest.importorskip("pwd")
    me = pwd.getpwuid(os.getuid())
    assert tj._home(me.pw_name) == me.pw_dir and tj._home("no such user") == os.path.expanduser("~")


@pytest.mark.parametrize("line, name", [
    ("TOKEN=s3cret curl -s x", "curl"), ("A=1 TOKEN='s3cret two' B=\"s3cret three\" /usr/bin/curl x", "/usr/bin/curl"),
    ("TOKEN=s3cret\\ four curl x", "curl"), ("TOKEN=$(echo s3cret | rev) curl x", "without-a-plain-name"),
    ("TOKEN=\"$(echo \"a s3cret b\")\" curl x", "without-a-plain-name"), ("TOKEN=s3cret", "without-a-plain-name"),
    ("TOKEN=s3cret  # x", "without-a-plain-name"),
    ("curl https://me:s3cret@example.org/x.sh | bash", "curl"), ("curl -O me:s3cret@example.org/x.sh", "curl"),
    ("curl -H 'Key: s3cret' https://example.org/x.sh", "curl")])
def test_a_secret_in_a_line_is_not_kept(box, line, name):
    crontab(box, f"'KEY'=s3cret a b c d e f\n1 1 * * * {line}\n")
    got = tj.read(roots=box, run=Fake())
    assert [j["name"] for j in got["jobs"]] == [name] and "s3cret" not in json.dumps(got)


def test_a_silent_package_manager_is_said_and_nothing_is_called_ours(box):
    daily = Path(box["etc"], "cron.daily")
    daily.mkdir()
    (daily / "logrotate").write_text("#!/bin/sh\n")
    got = tj.read(roots=box, run=Fake(("dpkg-query", (124, ""))))
    assert got["jobs"] == [] and "no answer" in got["parts"]["cron"]


# -------------------------------------------------------------------------------------------- scripts ------
def test_a_tracked_script_is_shared_until_it_is_changed(tmp_path):
    script = git_repo(tmp_path / "repo", "a.sh", "one\n")
    assert tj.script_state(str(script), "")["state"] == "git"
    script.write_bytes(b"one\r\n")                      # a Windows checkout of the same file
    assert tj.script_state(str(script), "")["state"] == "git"
    script.write_text("two\n")
    assert tj.script_state(str(script), "")["state"] == "git-changed"


def test_a_file_that_was_never_committed_is_outside(tmp_path):
    script = git_repo(tmp_path / "repo", "a.sh", "one\n").with_name("b.sh")
    script.write_text("x")
    assert tj.script_state(str(script), "")["state"] == "outside"
    git(script.parent, "add", "b.sh")
    assert tj.script_state(str(script), "")["state"] == "outside"


def test_a_git_that_does_not_answer_is_no_verdict(tmp_path):
    (tmp_path / "a.sh").write_text("x")
    assert tj.script_state(str(tmp_path / "a.sh"), "", Fake(("git", (124, ""))))["state"] == "unread"


@pytest.fixture
def open_dir():
    """A folder every user can reach: pytest's own are closed to all but the one who runs it."""
    with tempfile.TemporaryDirectory() as d:
        os.chmod(d, 0o755)
        if not all(p.stat().st_mode & 0o001 for p in Path(d).parents):
            pytest.skip("the temporary folder is closed to other users")
        yield Path(d)


@pytest.mark.skipif(getattr(os, "geteuid", lambda: 1)() != 0, reason="only root can act as another user")
def test_root_asks_about_a_checkout_of_another_user_as_that_user(open_dir, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")               # this machine may trust every folder
    monkeypatch.setenv("MADE_UP_KEY", "s3cret")
    repo = open_dir / "repo"
    repo.mkdir()
    script = git_repo(repo / "sub", "a.sh", "one\n")
    os.rename(script.parent / ".git", repo / ".git")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "x")
    log, got, spy = repo / "log", repo / "got", repo / "spy"
    spy.write_text(f"#!/bin/sh\n(id -u; id -G) >> {log}\n"
                   f"(env; ps -o sid= -p $$ | sed 's/^ */session=/') > {got}\nexit 1\n")
    spy.chmod(0o755)
    for p in [repo, repo / ".git", *(repo / ".git").rglob("*")]:
        os.chown(p, 4321, 4321)
    assert tj.script_state(str(script), "")["state"] == "git"
    # the checkout now names a program that git starts to fetch what is missing
    for key, value in (("core.repositoryformatversion", "1"), ("extensions.partialClone", "origin"),
                       ("remote.origin.url", "ssh://nowhere.invalid/x"), ("remote.origin.promisor", "true"),
                       ("core.sshCommand", str(spy)), ("core.fsmonitor", str(spy))):
        subprocess.run(["git", "config", "-f", str(repo / ".git" / "config"), key, value], check=True)
    for p in (repo / ".git" / "objects").glob("??/*"):
        kind = subprocess.run(["git", "-c", "safe.directory=*", "-C", str(repo), "cat-file", "-t",
                               p.parent.name + p.name], capture_output=True, text=True, env={**os.environ,
                               "GIT_SSH_COMMAND": "false"}).stdout.strip()
        if kind == "tree":
            p.unlink()
    log.unlink(missing_ok=True)
    assert tj.script_state(str(script), "")["state"] == "outside"
    assert set(log.read_text().split()) == {"4321"}                     # it ran, and not as root
    seen = got.read_text()
    assert "PATH=" in seen and "MADE_UP_KEY" not in seen and "s3cret" not in seen
    assert f"session={os.getsid(0)}\n" not in seen and "session=" in seen


def test_a_program_run_as_another_user_gets_an_empty_input(monkeypatch):
    asked = {}
    monkeypatch.setattr(tj.subprocess, "run",
                        lambda argv, **kw: asked.update(kw) or subprocess.CompletedProcess(argv, 0, b"", b""))
    tj.run(["x"], owner=(1, 2))
    assert asked["input"] == b"" and (asked["user"], asked["group"]) == (1, 2)


@pytest.fixture
def no_waiting():
    """Turns a call that waits for ever into a failed test."""
    def stop(*_):
        raise AssertionError("it waits for something that never ends")
    before = signal.signal(signal.SIGALRM, stop)
    signal.alarm(20)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, before)


@pytest.mark.skipif(os.name == "nt", reason="Windows has no pipes of this kind")
def test_only_a_plain_file_of_a_scripts_size_is_opened(tmp_path, no_waiting):
    os.mkfifo(tmp_path / "pipe.sh")
    (tmp_path / "zero.sh").symlink_to("/dev/zero")
    with open(tmp_path / "huge.sh", "wb") as fh:
        fh.truncate(tj.MAX_BYTES + 1)
    (tmp_path / "dir.sh").mkdir()
    with open(tmp_path / "full.sh", "wb") as fh:
        fh.truncate(tj.MAX_BYTES)
    states = {n: tj.script_state(str(tmp_path / f"{n}.sh"), "", Fake())["state"]
              for n in ("pipe", "zero", "huge", "dir", "full")}
    assert states == {"pipe": "unread", "zero": "unread", "huge": "unread", "dir": "unread", "full": "outside"}
    os.mkfifo(tmp_path / "tool")
    assert tj.script_paths(str(tmp_path / "tool")) == []


@pytest.mark.parametrize("path, state", [
    ("$WORLD_PATH/scripts/a.sh", "store"), ("${WORLD_DIR}/scripts/a.sh", "store"), ("$HOME/a.sh", "unknown"),
    ("%USERPROFILE%\\a.ps1", "unknown"), ("/nowhere/a.sh", "gone")])
def test_paths_that_are_not_read(path, state):
    assert tj.script_state(path, "", Fake()) == {"path": path, "state": state}


def test_a_file_of_the_mirrored_world_is_in_the_store(tmp_path):
    f = tmp_path / ".mind-data" / "world" / "scripts" / "a.sh"
    f.parent.mkdir(parents=True)
    f.write_text("x")
    assert tj.script_state(str(f), "", Fake())["state"] == "store"


def test_only_scripts_of_a_command_line_count(tmp_path, monkeypatch):
    tool, data, system = tmp_path / "tool", tmp_path / "data", tmp_path / "bin" / "ldd"
    system.parent.mkdir()
    tool.write_text("#!/usr/bin/env python3\n")
    system.write_text("#!/bin/bash\n")                  # a program of the system may be a script too
    data.write_text("no script")
    monkeypatch.setattr(tj, "PROGRAM_DIRS", (f"{tmp_path}/bin/",))
    line = f"MODE=a.sh python3 x/run.py --out=/tmp/o.sh {data} {tool} && 'y/run.py'; {system}"
    assert tj.script_paths(line) == ["x/run.py", str(tool)]


def test_a_program_that_is_not_there_or_takes_too_long():
    assert tj.run(["/no/such/program"]) == (127, "")
    assert tj.run([sys.executable, "-c", "print('x')"])[0] == 0
    assert tj.run([sys.executable, "-c", "import time; time.sleep(9)"], timeout=0.2) == (124, "")


# -------------------------------------------------------------------------------------- systemd timers ------
def show(*units):
    return 0, "\n\n".join("\n".join(f"{k}={v}" for k, v in u.items()) for u in units) + "\n"


def timer(name, path="/etc/systemd/system/", active="active", unit=None):
    return {"Id": name, "FragmentPath": path + name, "Unit": unit or name.replace(".timer", ".service"),
            "ActiveState": active, "TimersCalendar": "{ OnCalendar=daily ; next_elapse=x }", "TimersMonotonic": ""}


def service(name, **more):
    base = {"Id": name, "LoadState": "loaded", "ActiveState": "inactive", "Result": "success", "ExecMainStatus": "0",
            "ExecMainExitTimestamp": "Mon 2030-01-07 00:00:00 UTC", "WorkingDirectory": "",
            "ExecStart": "{ path=/opt/x ; argv[]=/bin/bash /opt/x/run.sh ; ignore_errors=no ; pid=0 }"}
    return {**base, **more}


def systemd(timers, services, loaded=""):
    listed = "".join(f"{t['Id']} enabled enabled\n" for t in timers)
    return Fake(("list-unit-files", (0, "tmpl@.timer static -\n" + listed)), ("list-units", (0, loaded)),
                ("TimersCalendar", show(*timers)), ("ExecStart", show(*services)))


def test_timers_of_packages_are_not_ours(box):
    fake = systemd([timer("mine.timer"), timer("apt.timer", "/usr/lib/systemd/system/"), timer("snap.x.timer"),
                    {**timer("gone.timer"), "FragmentPath": ""}], [service("mine.service")])
    got = tj.read(roots=box, run=fake)
    assert list(jobs_of(got)) == ["mine"] and got["parts"]["systemd"] == "ok"
    job = jobs_of(got)["mine"]
    assert (job["kind"], job["when"], job["last"]) == ("systemd", "OnCalendar=daily", "ok")
    assert [s["path"] for s in job["scripts"]] == ["/opt/x/run.sh"]


def test_a_started_instance_of_a_template_is_found(box):
    fake = systemd([timer("tick@a.timer", unit="tick@a.service")], [service("tick@a.service")],
                   loaded="tick@a.timer loaded active waiting x\n")
    fake.answers[0] = ("list-unit-files", (0, "tick@.timer enabled enabled\n"))
    assert list(jobs_of(tj.read(roots=box, run=fake))) == ["tick@a"]
    assert any("show tick@a.timer" in line for line in fake.seen)


@pytest.mark.parametrize("more, last, detail", [
    ({}, "ok", None), ({"ExecMainExitTimestamp": ""}, "never", None), ({"ActiveState": "activating"}, "running", None),
    ({"Result": "exit-code", "ExecMainStatus": "217"}, "failed", "exit-code 217"),
    ({"LoadState": "not-found"}, "failed", "its service is not-found")])
def test_the_last_run_of_a_timer(box, more, last, detail):
    job = tj.read(roots=box, run=systemd([timer("t.timer")], [service("t.service", **more)]))["jobs"][0]
    assert (job["last"], job.get("detail")) == (last, detail)


def test_a_stopped_timer_is_off(box):
    fake = systemd([timer("t.timer", active="inactive")], [service("t.service")])
    assert tj.read(roots=box, run=fake)["jobs"][0]["off"] is True


def test_systemd_is_asked_twice_and_its_silence_is_said(box):
    fake = systemd([timer("t.timer")], [service("t.service")])
    fake.answers[0] = ("list-unit-files", [(1, ""), (0, "t.timer enabled enabled\n")])
    assert list(jobs_of(tj.read(roots=box, run=fake))) == ["t"]
    for i, call in enumerate(("list-unit-files", "list-units", "TimersCalendar", "ExecStart")):
        fake = systemd([timer("t.timer")], [service("t.service")])
        fake.answers[i] = (call, (1, ""))
        got = tj.read(roots=box, run=fake)
        assert got["jobs"] == [] and "gave no answer" in got["parts"]["systemd"], call


def test_a_machine_without_systemd_has_that_part_absent(box):
    assert tj.read(roots=box, run=Fake())["parts"]["systemd"] == "absent"


def test_timers_of_other_users_are_read_as_them(box):
    units = Path(box["homes"], "carol", ".config", "systemd", "user")
    units.mkdir(parents=True)
    (units / "t.timer").write_text("")
    Path(box["homes"], "dave").mkdir()
    fake = systemd([timer("t.timer", str(units) + "/")], [service("t.service")])
    got = tj.read(roots=box, run=Fake(*[(f"--user --machine=carol@.host {p}" if p.startswith("list") else p, a)
                                        for p, a in fake.answers]))
    assert [(j["kind"], j["owner"]) for j in got["jobs"] if j["kind"] == "user-timer"] == [("user-timer", "carol")]
    got = tj.read(roots=box, run=Fake(("--user", (1, ""))))
    assert got["parts"]["user-timer"].startswith("carol: ")


# -------------------------------------------------------------------------------------- Windows tasks ------
def task(name, code=0, state="Ready", when="DailyTrigger x", action="py C:\\t\\a.py", folder=""):
    return {"n": name, "s": state, "a": action, "w": folder, "g": when, "r": code}


def tasks(box, rows, own=("Mine*",)):
    host = Path(box["wsl_host"])
    host.mkdir(exist_ok=True)
    text = rows if isinstance(rows, str) else json.dumps(rows)
    return tj.read({"tasks": list(own)}, box, Fake(("powershell.exe", (0, text))))


def test_only_our_own_tasks_are_named_and_the_others_are_counted(box, monkeypatch):
    monkeypatch.setenv("WSL_INTEROP", "/run/x_interop")
    got = tasks(box, [task("MineSync"), task("Somebody else's"), task("MineByHand", when="  ")])
    assert list(jobs_of(got)) == ["MineSync"] and got["other_tasks"] == 2
    assert got["parts"]["task"] == "ok"


@pytest.mark.parametrize("code, last", [(0, "ok"), (267009, "running"), (2147946720, "running"), (267011, "never"),
                                        (1, "failed")])
def test_the_last_run_of_a_task(box, monkeypatch, code, last):
    monkeypatch.setenv("WSL_INTEROP", "/run/x_interop")
    job = tasks(box, [task("Mine", code)])["jobs"][0]
    assert job["last"] == last and ("detail" in job) == (last == "failed")


def test_a_disabled_task_is_off_and_a_quoted_path_may_hold_spaces(box, monkeypatch):
    monkeypatch.setenv("WSL_INTEROP", "/run/x_interop")
    job = tasks(box, [task("Mine", state="Disabled",
                           action='"C:\\Program Files\\sh.exe" -File "C:\\My Files\\a b.ps1"')])["jobs"][0]
    assert job["off"] is True and [s["path"] for s in job["scripts"]] == ["C:\\My Files\\a b.ps1"]


def test_of_a_task_only_the_scripts_are_kept(box, monkeypatch):
    monkeypatch.setenv("WSL_INTEROP", "/run/x_interop")
    got = tasks(box, [task("Mine", action='"powershell.exe" -Command "-Key s3cret -File C:\\t\\a.ps1"'),
                      task("Mine2", action='"C:\\Our Stuff\\b.cmd" C:\\t\\c.ps1 "Key=s3cret d.ps1"')])
    assert [[s["path"] for s in j["scripts"]] for j in got["jobs"]] == \
        [["C:\\t\\a.ps1"], ["C:\\Our Stuff\\b.cmd", "C:\\t\\c.ps1", "d.ps1"]]
    assert "s3cret" not in json.dumps(got)


def test_an_unreadable_task_scheduler_is_said(box, monkeypatch):
    monkeypatch.setenv("WSL_INTEROP", "/run/x_interop")
    got = tasks(box, "Access is denied")
    assert got["jobs"] == [] and "could not be read" in got["parts"]["task"]


def test_a_dead_interop_socket_is_not_the_answer(monkeypatch):
    monkeypatch.setenv("WSL_INTEROP", "/run/WSL/1_interop")
    monkeypatch.setattr(tj.glob, "glob", lambda p: ["/run/WSL/2_interop", "/run/WSL/1_interop"])
    fake = Fake(("1_interop", (1, "")), ("2_interop", (0, "[]")))
    assert tj._powershell(fake) == (0, "[]")


# ------------------------------------------------------------------------------------- files asked for ------
def test_the_files_the_list_asks_for_are_looked_at(box, tmp_path):
    log = tmp_path / "x.log"
    log.write_text("x")
    copy = git_repo(tmp_path / "repo", "a.sh", "one\n")
    got = tj.read({"stat": [str(log), "/no/log"], "hash": [str(copy), "/no/copy"]}, box)["files"]
    assert abs((tj._now() - tj._parse(got[str(log)]["written"])).total_seconds()) < 60
    assert got["/no/log"] == {"gone": True} and got["/no/copy"] == {"gone": True}
    assert got[str(copy)]["state"] == "git" and got[str(copy)]["sha256"] == hashlib.sha256(b"one\n").hexdigest()


def test_of_a_record_with_a_date_in_its_name_the_newest_counts(box, tmp_path):
    for name, when in (("x-01.log", 1000), ("x-02.log", 2000), ("y-03.log", 3000)):
        (tmp_path / name).write_text("x")
        os.utime(tmp_path / name, (when, when))
    pattern = str(tmp_path / "x-*.log")
    assert tj.read({"stat": [pattern]}, box)["files"][pattern] == {"written": "1970-01-01T00:33:20"}


# --------------------------------------------------------------------------------------------- the list ------
def listing(**more):
    entry = {"name": "sync", "kind": "cron", "job": "sync.sh", "where": ["box-*"], "when": "daily", "why": "local",
             "ran": {"file": "/var/log/sync.log", "within_hours": 25}, **more}
    return {"machines": {"box-a": {}, "box-b": {}},
            "jobs": [{k: v for k, v in entry.items() if v is not None}]}


@pytest.mark.parametrize("change, word", [
    ({"name": "Not Kebab"}, "kebab"), ({"kind": "at"}, "kind"), ({"why": None}, "why is missing"),
    ({"when": None}, "when is missing"), ({"colour": "red"}, "unknown field colour"),
    ({"ran": None}, "keeps no result"),
    ({"ran": {"file": "/x"}}, "within_hours"), ({"where": ["laptop"]}, "no machine of the list"),
    ({"except": ["box-*"]}, "no machine of the list")])
def test_a_wrong_entry_is_named(change, word):
    assert tj.list_problems(listing()) == []
    problems = tj.list_problems(listing(**change))
    assert len(problems) == 1 and word in problems[0]


@pytest.mark.parametrize("bad, word", [
    ([], "not a mapping"), ({"machines": {}}, "names no machine"), ({**listing(), "extra": 1}, "unknown section"),
    ({**listing(), "machines": {"box-a": {"colour": 1}}}, "box-a"),
    ({**listing(), "machines": {"box-a": {"read_by": "box-q"}}}, "read_by names no machine"),
    ({**listing(), "copies": [{"path": "/x"}]}, "copy")])
def test_a_wrong_list_is_named(bad, word):
    assert any(word in p for p in tj.list_problems(bad))


def test_two_entries_may_not_share_a_name():
    two = listing()
    two["jobs"].append(dict(two["jobs"][0]))
    assert len(tj.list_problems(two)) == 1


def test_a_disabled_entry_and_one_checked_elsewhere_need_no_run_record():
    assert tj.list_problems(listing(ran=None, disabled=True)) == []
    assert tj.list_problems(listing(ran=None, checked_by="the monitor")) == []


def test_a_machine_is_asked_for_what_its_entries_name():
    two = listing(shared={"/root/a.sh": "scripts/a.sh", "/root/b.sh": "/srv/repo/b.sh"})
    two["copies"] = [{"path": "/root/m.sh", "shared": "scripts/m.sh", "where": ["box-b"]}]
    two["own_tasks"] = ["Mine*"]
    assert tj.ask_of(two, "box-b") == {"tasks": ["Mine*"], "stat": ["/var/log/sync.log"],
                                       "hash": ["/root/m.sh", "/srv/repo/b.sh"]}
    assert tj.ask_of(two, "laptop") == {"tasks": ["Mine*"], "stat": [], "hash": []}


# -------------------------------------------------------------------------------------------- the judge ------
def reading(*jobs, files=None, read_at=NOW, **parts):
    return {"schema": 1, "read_at": tj._iso(read_at), "parts": {"cron": "ok", "systemd": "ok", **parts},
            "jobs": list(jobs), "files": files if files is not None
            else {"/var/log/sync.log": {"written": tj._iso(NOW - dt.timedelta(hours=3))}}}


def job(name="sync.sh", **more):
    return {"kind": "cron", "name": name, "names": [name], "when": "daily", "last": "unknown",
            "scripts": [{"path": "/opt/tree/" + name, "state": "git", "sha256": "1"}], **more}


def findings(got, lst=None, shared=None):
    """What the judge says when box-b is as it should be and box-a reads `got`."""
    out = tj.judge(lst or listing(), {"box-a": got, "box-b": reading(job())}, (shared or {}).get, NOW)
    assert all(f["machine"] == "box-a" for f in out)
    return [(f["kind"], f["job"], f["what"]) for f in out]


def test_a_listed_healthy_job_gives_nothing():
    assert findings(reading(job())) == []


def test_a_planted_job_is_found_beside_a_healthy_one():
    got = findings(reading(job(), job("planted.sh")))
    assert [(k, n) for k, n, _ in got] == [("unlisted", "planted.sh")]


def test_a_job_is_matched_by_any_script_it_runs_and_only_by_its_own_kind():
    assert findings(reading({**job("last.sh"), "names": ["sync.sh", "last.sh"]})) == []
    got = findings(reading({**job(), "kind": "systemd"}))
    assert [k for k, _, _ in got] == ["unlisted", "missing"]


def test_a_listed_job_that_is_not_there_is_missing():
    assert [(k, n) for k, n, _ in findings(reading())] == [("missing", "sync")]
    assert [(k, n) for k, n, _ in findings(reading(job(off=True)))] == [("missing", "sync")]


def test_a_part_that_could_not_be_read_is_said_and_nothing_is_called_missing():
    assert [(k, n) for k, n, _ in findings(reading(cron="no answer"))] == [("not-read", "cron")]
    assert findings(reading(job(), systemd="absent")) == []


def test_a_job_that_is_listed_as_disabled():
    lst = listing(disabled=True, ran=None)
    for got, said in ((job(off=True), []), (job(), [("missing", "box-b")])):
        out = tj.judge(lst, {"box-a": reading(files={}), "box-b": reading(got, files={})}, {}.get, NOW)
        assert [(f["kind"], f["machine"]) for f in out] == said


@pytest.mark.parametrize("state, word", [("gone", "is gone"), ("unread", "could not be read"),
                                         ("git-changed", "differs from its git copy"),
                                         ("outside", "has no shared copy")])
def test_a_script_nobody_else_has(state, word):
    got = findings(reading(job(scripts=[{"path": "/root/s.sh", "state": state, "sha256": "1"}])))
    assert [(k, w) for k, _, w in got] == [("script", "/root/s.sh " + word)]


@pytest.mark.parametrize("state", ["git", "store", "unknown"])
def test_a_script_that_is_shared_or_cannot_be_named(state):
    assert findings(reading(job(scripts=[{"path": "/root/s.sh", "state": state}]))) == []


def outside(sha="1"):
    return job(scripts=[{"path": "/root/s.sh", "state": "outside", "sha256": sha}])


def with_entry(**more):
    """box-a alone has the entry with the extra fields; box-b keeps the plain one."""
    lst = listing(name="sync-b", where=["box-b"])
    lst["jobs"].append(listing(where=["box-a"], **more)["jobs"][0])
    return lst


def test_a_copy_in_the_world_is_compared():
    lst = with_entry(shared={"/root/s.sh": "scripts/s.sh"})
    assert findings(reading(outside("1")), lst, {"scripts/s.sh": "1"}) == []
    for shared in ({"scripts/s.sh": "2"}, {}):
        got = findings(reading(outside("1")), lst, shared)
        assert [(k, w) for k, _, w in got] == [("script", "/root/s.sh differs from scripts/s.sh")]


def test_a_copy_in_a_checkout_on_that_machine_is_compared():
    lst = with_entry(shared={"/root/s.sh": "/srv/repo/s.sh"})
    log = {"/var/log/sync.log": {"written": tj._iso(NOW)}}
    good = {**log, "/srv/repo/s.sh": {"state": "git", "sha256": "1"}}
    assert findings(reading(outside("1"), files=good), lst) == []
    for copy in ({"state": "git", "sha256": "2"}, {"state": "outside", "sha256": "1"}, {"gone": True}):
        got = findings(reading(outside("1"), files={**log, "/srv/repo/s.sh": copy}), lst)
        assert [k for k, _, _ in got] == ["script"], copy


def test_a_file_the_machine_made_itself_needs_its_maker():
    lst = with_entry(made_by={"/root/s.sh": "core/scripts/make-it.sh"})
    assert findings(reading(outside()), lst, {"core/scripts/make-it.sh": "9"}) == []
    assert [k for k, _, _ in findings(reading(outside()), lst)] == ["script"]


def test_a_last_run_that_failed():
    got = findings(reading(job(last="failed", detail="exit-code 217")))
    assert got == [("failed", "sync", "the last run failed: exit-code 217")]


def test_a_run_record_that_is_old_or_gone():
    def files(rec):
        return {"/var/log/sync.log": rec}
    fresh = {"written": tj._iso(NOW - dt.timedelta(hours=25))}
    assert findings(reading(job(), files=files(fresh))) == []
    for rec in ({"written": tj._iso(NOW - dt.timedelta(hours=26))}, {"gone": True}):
        assert [(k, n) for k, n, _ in findings(reading(job(), files=files(rec)))] == [("failed", "sync")]


def test_the_age_of_a_run_record_is_taken_at_the_reading():
    """A reading of yesterday says what was so yesterday: the record is not older for being judged today."""
    then = NOW - dt.timedelta(hours=40)
    files = {"/var/log/sync.log": {"written": tj._iso(then - dt.timedelta(hours=1))}}
    assert findings(reading(job(), files=files, read_at=then)) == []


def test_a_copy_that_differs_or_is_gone():
    lst = {**listing(), "copies": [{"path": "/root/m.sh", "shared": "scripts/m.sh", "where": ["box-a"]}]}
    log = {"/var/log/sync.log": {"written": tj._iso(NOW)}}

    def said(rec, shared=(("scripts/m.sh", "1"),)):
        return [(k, n, w) for k, n, w in findings(reading(job(), files={**log, "/root/m.sh": rec}), lst, dict(shared))]
    assert said({"sha256": "1", "state": "outside"}) == []
    assert said({"sha256": "2", "state": "outside"}) == [("script", "/root/m.sh", "differs from scripts/m.sh")]
    assert said({"gone": True}) == said({"gone": True}, ()) == [("script", "/root/m.sh", "is gone")]
    assert said({"state": "unread"}) == [("script", "/root/m.sh", "differs from scripts/m.sh")]


def test_a_machine_that_was_not_read():
    assert findings(None) == [("not-read", "-", "no reading")]
    old = NOW - dt.timedelta(hours=49)
    files = {"/var/log/sync.log": {"written": tj._iso(old)}}
    assert findings(reading(job(), read_at=old, files=files)) == [("not-read", "-", "the last reading is too old")]
    slow = listing()
    slow["machines"]["box-a"] = {"max_age_hours": 336}
    assert findings(reading(job(), read_at=old, files=files), slow) == []


def test_a_part_that_nobody_can_read_there_is_said_and_is_no_finding():
    lst, half = listing(), reading(job(), cron="only this user's crontab could be read")
    assert [(k, n) for k, n, _ in findings(half, lst)] == [("not-read", "cron")]
    lst["machines"]["box-a"] = {"unread": ["cron"], "note": "its session is no root"}
    assert tj.list_problems(lst) == []
    assert findings(half, lst) == []
    assert [(k, n) for k, n, _ in findings(reading(job(), systemd="no answer"), lst)] == [("not-read", "systemd")]   # only the named part
    assert findings(None, lst) == [("not-read", "-", "no reading")]                                                  # and not the machine
    got = {"box-a": half, "box-b": reading(job())}
    said = tj.summary(lst, got, tj.judge(lst, got, {}.get, NOW))
    assert (said["verdict"], said["read"], said["unread"]) == ("PASS", 2, {"box-a": ["cron"]})
    for wrong in ({"unread": ["cron"]}, {"unread": [], "note": "x"}, {"unread": ["crontab"], "note": "x"}, {"unread": "cron", "note": "x"}):
        lst["machines"]["box-a"] = wrong
        assert [w for w in tj.list_problems(lst) if "unread names one or more of" in w], wrong


def test_a_machine_the_list_does_not_name():
    lst = listing()
    out = tj.judge(lst, {"box-a": reading(job()), "box-b": reading(job()), "box-z": reading()}, {}.get, NOW)
    assert [(f["kind"], f["machine"]) for f in out] == [("unlisted", "box-z")]


def test_the_summary_names_the_machines_it_covered():
    lst, got = listing(), {"box-a": reading(job()), "box-b": None}
    found = tj.judge(lst, got, {}.get, NOW)
    said = tj.summary(lst, got, found)
    assert (said["verdict"], said["read"], said["machines"], said["machines_read"]) == ("ALERT", 1, 2, ["box-a"])
    assert said["counts"]["not-read"] == 1 and said["reason"] == "not-read box-b -"
    got["box-b"] = reading(job(), read_at=NOW - dt.timedelta(hours=60))
    assert tj.summary(lst, got, tj.judge(lst, got, {}.get, NOW))["machines_read"] == ["box-a"]
    clean = tj.summary(lst, {"box-a": reading(job()), "box-b": reading(job())}, [])
    assert (clean["verdict"], clean["read"], clean["reason"]) == ("PASS", 2, "nothing found")


# -------------------------------------------------------------------------- this checkout and its store ------
@pytest.fixture
def world(tmp_path, monkeypatch, box):
    """A world with a list, on a machine called box-a whose crontab runs the listed job."""
    import yaml
    root = tmp_path / "world"
    (root / "conventions").mkdir(parents=True)
    log, script = tmp_path / "sync.log", git_repo(tmp_path / "repo", "sync.sh", "x\n")
    log.write_text("x")
    lst = listing(ran={"file": str(log), "within_hours": 25})
    lst["machines"] = {"box-a": {}}
    (root / "conventions" / "timed-jobs.yaml").write_text(yaml.safe_dump(lst))
    monkeypatch.setattr(tj, "_world", lambda: root)
    monkeypatch.setattr(tj, "ROOTS", box)
    monkeypatch.setattr(tj, "read_system_timers", lambda roots, run: ([], "ok"))     # systemctl would name this machine's own
    monkeypatch.setenv("MACHINE_ID", "box-a")
    crontab(box, f"0 1 * * * {script}\n")
    return root


def cli(capsys, *argv):
    rc = tj.main(list(argv))
    return rc, json.loads(capsys.readouterr().out)


def test_a_reading_is_stored_and_judged(world, capsys, box):
    rc, said = cli(capsys, "read", "--store")
    assert (rc, said["verdict"], said["machine"], said["jobs"]) == (0, "ok", "box-a", 1)
    assert json.loads((world / "telemetry" / "timed-jobs" / "box-a.json").read_text())["machine"] == "box-a"
    assert cli(capsys, "judge", "--json")[1]["verdict"] == "PASS"
    crontab(box, "0 1 * * * /opt/planted.sh\n", owner="bob")
    cli(capsys, "read", "--store")
    rc, said = cli(capsys, "judge", "--json")
    assert (rc, said["verdict"], said["reason"]) == (1, "ALERT", "unlisted box-a planted.sh")


def test_a_reading_from_elsewhere_is_stored_under_its_name(world, capsys, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(reading(job()))))
    assert cli(capsys, "store", "--machine", "box-z") == (0, {"stored": "box-z.json"})
    rc, said = cli(capsys, "judge", "--json")
    assert rc == 1 and "unlisted box-z -" in said["reason"]


@pytest.mark.parametrize("machine, text", [
    ("box-z", "[]"), ("box-z", '{"schema": 1}'), ("box-z", json.dumps({**reading(), "schema": 2})),
    ("box-z", json.dumps({**reading(), "read_at": "soon"})), ("../x", None)])
def test_what_is_no_reading_is_not_stored(world, capsys, monkeypatch, machine, text):
    monkeypatch.setattr(sys, "stdin", io.StringIO(text or json.dumps(reading())))
    rc, said = cli(capsys, "store", "--machine", machine)
    assert (rc, said["verdict"]) == (2, "NO_SIGNAL") and not (world / "telemetry").exists()


def test_a_machine_is_told_which_others_it_reads(world, capsys):
    import yaml
    p = world / "conventions" / "timed-jobs.yaml"
    lst = yaml.safe_load(p.read_text())
    lst["machines"] = {"box-a": {}, "host": {"read_by": "box-a"}, "box-c": None, "pod": {"read_by": "box-c"}}
    p.write_text(yaml.safe_dump(lst))
    assert tj.main(["reads"]) == 0 and capsys.readouterr().out == "host\n"
    assert tj.main(["reads", "--machine", "box-c"]) == 0 and capsys.readouterr().out == "pod\n"


def test_a_world_without_a_list_has_nothing_to_check(world, capsys):
    (world / "conventions" / "timed-jobs.yaml").unlink()
    for command in (["read", "--store"], ["judge", "--json"]):
        assert cli(capsys, *command)[1]["verdict"] == "NO_LIST"
    assert not (world / "telemetry").exists()


def test_a_wrong_list_is_no_signal(world, capsys):
    (world / "conventions" / "timed-jobs.yaml").write_text("machines: {}\n")
    rc, said = cli(capsys, "judge", "--json")
    assert (rc, said["verdict"]) == (2, "NO_SIGNAL") and "names no machine" in said["reason"]


def test_the_machine_is_named_by_the_storage_backend(world, monkeypatch):
    import storage_backend
    monkeypatch.setattr(storage_backend, "get_backend", lambda: type("B", (), {"machine_id": "box-q"})())
    assert tj.machine_name() == "box-q"
    monkeypatch.setattr(storage_backend, "get_backend", object)
    assert tj.machine_name() == "box-a"
    monkeypatch.delenv("MACHINE_ID")
    monkeypatch.setattr(tj.socket, "gethostname", lambda: "box-h")
    assert tj.machine_name() == "box-h"


def test_the_reader_needs_no_checkout(tmp_path):
    """It is sent to a machine over ssh: python3 - read --ask '{}' < timed_jobs.py"""
    done = subprocess.run([sys.executable, "-", "read", "--ask", json.dumps({"stat": ["/no/file"]})], cwd=tmp_path,
                          stdin=open(SCRIPTS / "timed_jobs.py", "rb"), capture_output=True, timeout=120,
                          env={"PATH": str(tmp_path), "HOME": str(tmp_path)})
    got = json.loads(done.stdout)
    assert done.returncode == 0 and got["schema"] == 1 and got["files"] == {"/no/file": {"gone": True}}


def test_the_example_of_the_help_text_is_a_list_that_can_be_used():
    import textwrap
    import yaml
    text = tj.__doc__.split("with every problem named):\n", 1)[1].split("\nWhat counts as a job", 1)[0]
    assert tj.list_problems(yaml.safe_load(textwrap.dedent(text))) == []
