#!/usr/bin/env python3
"""timed_jobs.py - the timed jobs of every machine, read on the machine and judged against one declared list.

A timed job has three parts: its script, its schedule and a check that it ran. Work that must happen once at a set
time, whoever is working, belongs on the core clock (clock.py), which has all three. What runs on a machine's own cron,
systemd or Task Scheduler is declared in world/conventions/timed-jobs.yaml, and this script finds what is not.

  read [--store]   list the timed jobs of THIS machine. housekeeping-tick lane J runs it on every machine once a day;
                   --store keeps the reading in world/telemetry/timed-jobs/<machine>.json. It judges nothing. It needs
                   only the standard library, so it can be sent to a machine without a checkout:
                   ssh box python3 - read --ask '<what ask prints>' < timed_jobs.py | timed_jobs.py store --machine box
  reads            print the machines the list gives this one to read (read_by), one per line.
  ask              print, as JSON, what the list wants a reading of --machine to look at (files, run records, tasks).
  store            keep a reading that came from elsewhere (stdin) under --machine.
  judge            read every stored reading and compare it with the list. Findings, by kind:
                     unlisted  a job, or a machine, the list does not name
                     missing   a listed job that is not on its machine, or one listed as disabled that is on
                     script    a script that has no shared copy, differs from it, or is gone
                     failed    a last run that failed, or a run record older than the entry allows
                     not-read  a machine without a reading, with an old one, or with a part that could not be read
                   Exit 0 = PASS, 1 = ALERT (findings), 2 = NO_SIGNAL (the list or the store could not be read).

THE LIST (a wrong one is refused as a whole, with every problem named):

  own_tasks: ["Widget*"]          # Windows: tasks that are ours, by name; every other task is only counted
  machines:
    box-a: {}                     # its own housekeeping tick reads it, at least every max_age_hours (48)
    box-b: {read_by: box-a}       # it runs no tick: a clock job on box-a sends the reader
    laptop-1: {max_age_hours: 336}
    laptop-2: {unread: [cron], note: "its session is no root"}   # a part that nobody can read there: said with every
                                  # verdict, and no finding
  jobs:
    - name: widget-sync           # kebab-case, unique
      kind: cron                  # cron | systemd | user-timer | task
      job: widget_sync.sh         # cron: the file name of a script the line runs (or its first word); else the name of
                                  # the timer or task. * is allowed
      where: ["box-*"]            # machine names; except takes some out
      when: "every 20 minutes"    # for people
      why: "work about the machine itself"     # why it is not on the core clock
      ran: {file: /var/log/widget.log, within_hours: 2}  # cron keeps no result, so an entry of kind cron names a file
                                  # every run writes (of files that match a *, the newest), or checked_by: what else
                                  # reports a run that did not happen
      shared: {/root/widget.sh: scripts/widget.sh}       # a script outside the checkout, and its copy: under world/, or
                                  # core/..., or the full path of a tracked file in a git checkout on that machine
      made_by: {/etc/widget.env: core/scripts/widget-install.sh}   # a file the machine made itself, and what makes it
      disabled: true              # it must be switched off, or gone
  copies:                         # other files on machines that must equal their shared copy
    - {path: /root/mailer.sh, shared: scripts/mailer.sh, where: [box-a]}

What counts as a job of ours: every line of a user's crontab; a file in /etc/cron.* or a timer in /etc/systemd/system
that no package installed; a user's own systemd timers; a Windows task that own_tasks names (a WSL guest reads those of
its Windows host, so one laptop is one machine). A script is shared when it is under world/, is as the last commit of
its git checkout has it, or equals the copy its entry names.

Not seen: a timer made with systemd-run, crontabs kept anywhere but in /var/spool/cron/crontabs, and a second line that
runs the same script. A line without a script goes by the name of its program, so one entry covers all lines of it.

A reading mostly runs as root and looks at what other users wrote. So it opens plain files of a script's size only,
starts nothing they chose with root's rights, and keeps names and paths, never the rest of a command line.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import fnmatch
import glob
import hashlib
import json
import os
import re
import socket
import stat
import subprocess
import sys
from pathlib import Path

_FILE = globals().get("__file__")            # absent when the script arrives on stdin
SCRIPT_DIR = Path(_FILE).resolve().parent if _FILE else None
KINDS = ("cron", "systemd", "user-timer", "task")
DEFAULT_MAX_AGE_HOURS = 48.0
PACKAGE_DIRS = ("/usr/lib/", "/lib/", "/run/")               # unit files a package or the system put there
PROGRAM_DIRS = ("/usr/bin/", "/bin/", "/usr/sbin/", "/sbin/", "/usr/lib/", "/lib/", "/snap/")
SUFFIXES = (".sh", ".py", ".ps1", ".vbs", ".js", ".mjs", ".bat", ".cmd", ".pl")
WORLD_VAR = re.compile(r"^\$\{?WORLD_(?:PATH|DIR)\}?/")
MAX_BYTES = 4 << 20                                          # no script and no crontab is larger
ROOTS = {"spool": "/var/spool/cron/crontabs", "etc": "/etc", "homes": "/home", "root_home": "/root",
         "wsl_host": "/mnt/c/Windows/System32"}


def _now() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None, microsecond=0)


def _iso(t: _dt.datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S")


def _parse(s) -> _dt.datetime | None:
    try:
        return _dt.datetime.fromisoformat(str(s))
    except ValueError:
        return None


def run(argv, timeout=40, stdin=None, owner=None):
    """(return code, stdout). 127 = no such program, 124 = it took too long. owner: run it as this (uid, gid), and give
    it nothing of ours: no environment, which can hold keys, no input and no terminal."""
    kw = {"creationflags": 0x08000000} if os.name == "nt" else {}      # CREATE_NO_WINDOW
    if owner:
        stdin, kw = b"", {"user": owner[0], "group": owner[1], "extra_groups": [], "env": {"PATH": os.defpath},
                          "start_new_session": True}
    try:
        p = subprocess.run(argv, capture_output=True, timeout=timeout, input=stdin, **kw)
    except FileNotFoundError:
        return 127, ""
    except (subprocess.TimeoutExpired, OSError):
        return 124, ""
    return p.returncode, p.stdout.decode("utf-8", "replace")


# ------------------------------------------------------------------------------------------ scripts ------
def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_file(path: str, first: int = 0) -> bytes:
    """What a plain file holds, or its first bytes. OSError for anything else: a pipe or a device may never end, and
    opening one can set something off."""
    if not stat.S_ISREG(os.stat(path).st_mode):
        raise OSError("not a plain file")
    with open(path, "rb") as fh:
        data = fh.read(first or MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise OSError("too large")
    return data


def script_paths(command: str) -> list:
    """The scripts a command line runs, as written, one per file name: what ends in a script suffix, and any other
    file given by its full path outside the system's program directories that starts with #!. A web address is no
    path, and it can hold a login."""
    out, seen = [], set()
    for tok in re.findall(r"[^\s;|&<>()'\"`]+", command):
        tok = tok.rstrip(",:")
        name = re.split(r"[\\/]", tok)[-1]
        if not name or name in seen or "=" in tok or re.search(r"://|:[^/\\]*@", tok):
            continue
        if not name.lower().endswith(SUFFIXES):
            if not tok.startswith("/") or tok.startswith(PROGRAM_DIRS):
                continue
            try:
                if read_file(tok, 2) != b"#!":
                    continue
            except OSError:
                continue
        seen.add(name)
        out.append(tok)
    return out


def _local(path: str) -> str:
    """A Windows path as this system opens it: a WSL guest sees drive C: as /mnt/c."""
    m = re.match(r"^([A-Za-z]):[\\/](.*)$", path) if os.name != "nt" else None
    return f"/mnt/{m.group(1).lower()}/" + m.group(2).replace("\\", "/") if m else path


def _committed(full: str, run) -> str | None:
    """The blob id the last commit has for a file of a git checkout, "" when it has none, None without an answer. git
    may start a program that the checkout's own settings name. So its check of who owns the checkout stays on, and where
    it refuses root, root asks as the owner: whatever starts then has the owner's rights."""
    top, name = os.path.split(full)
    argv = ["git", "-C", top, "ls-tree", "HEAD", "--", name]
    rc, text = run(argv)
    if rc == 128 and os.name != "nt" and os.geteuid() == 0:
        while top != os.path.dirname(top) and not os.path.lexists(os.path.join(top, ".git")):
            top = os.path.dirname(top)
        owner = os.stat(top)
        if owner.st_uid:
            rc, text = run(argv, owner=(owner.st_uid, owner.st_gid))
    return None if rc == 124 else text.split()[2] if rc == 0 and text.strip() else ""


def _home(user: str) -> str:
    try:
        import pwd
        return pwd.getpwnam(user).pw_dir
    except (ImportError, KeyError):
        return os.path.expanduser("~")


def script_state(path: str, cwd: str, run=run) -> dict:
    """Where a script stands: store (under world/), git, git-changed, outside, gone, unread or unknown, and its
    sha256."""
    row = {"path": path}
    if WORLD_VAR.match(path):
        return {**row, "state": "store"}
    if "$" in path or "%" in path:
        return {**row, "state": "unknown"}
    full = os.path.normpath(os.path.join(_local(cwd) or os.sep, os.path.expanduser(_local(path))))
    try:
        data = read_file(full)
    except (FileNotFoundError, NotADirectoryError):
        return {**row, "state": "gone"}
    except OSError:
        return {**row, "state": "unread"}
    row["sha256"] = _sha(data)
    if "/.mind-data/world/" in full.replace("\\", "/"):
        return {**row, "state": "store"}
    blob = _committed(full, run)
    if blob is None:
        return {**row, "state": "unread"}
    if blob:
        same = blob in (hashlib.sha1(b"blob %d\0" % len(d) + d).hexdigest()
                        for d in (data, data.replace(b"\r\n", b"\n")))
        return {**row, "state": "git" if same else "git-changed"}
    return {**row, "state": "outside"}


def _job(kind: str, name: str, when: str, command: str, cwd: str = "", run=run, **more) -> dict:
    scripts = [script_state(p, cwd, run) for p in script_paths(command)]
    return {"kind": kind, "name": name, "when": when, "scripts": scripts, "last": "unknown", **more}


# --------------------------------------------------------------------------------------------- cron ------
def _program(command: str) -> str:
    """The first word of a command, after the settings in front of it: one of those can be a secret. Where it is not
    plain which word that is, no word is kept."""
    word = re.sub(r"""^(?:\w+=(?:"[^"`()]*"|'[^']*'|\\.|[^\s"'\\`()])*\s+)+""", "", command).split()
    return word[0] if word and re.fullmatch(r"[\w./+-]{1,80}", word[0]) else "without-a-plain-name"


def _cron_line(line: str, owner: str, with_user: bool, run) -> dict | None:
    line = line.strip()
    if not re.match(r"(@[a-z]+|[\d*][\d*/,-]*)\s", line):         # a comment, a setting or nothing
        return None
    head = 1 if line.startswith("@") else 5
    cols = line.split(None, head + (1 if with_user else 0))
    if len(cols) <= head:
        return None
    home = _home(cols[head] if with_user else owner)            # cron starts the line there, and ~ means it
    command = re.split(r"\s#\s", cols[-1])[0]
    command = re.sub(r"(?<![^\s'\"])(~|\$HOME|\$\{HOME\})(?=/)", lambda _: home, command)
    cd = re.search(r"\bcd\s+['\"]?([^\s;&|'\"]+)", command)
    job = _job("cron", "", " ".join(cols[:head]), command, os.path.join(home, cd.group(1) if cd else ""), run)
    names = [re.split(r"[\\/]", s["path"])[-1] for s in job["scripts"]]
    # the last one names the job: what comes before it in a line sets up its environment
    return {**job, "name": names[-1] if names else _program(command), "names": names, "owner": owner}


def read_cron(roots: dict, run) -> tuple:
    jobs, state = [], "ok"

    def ours(path):
        nonlocal state
        rc = run(["dpkg-query", "-S", path])[0]
        if rc == 124:
            state = "the package manager gave no answer"
        return rc not in (0, 124)

    files = [(f, os.path.basename(f), False) for f in sorted(glob.glob(roots["spool"] + "/*"))]
    if not os.access(roots["spool"], os.R_OK) and os.path.isdir(roots["spool"]):
        rc, text = run(["crontab", "-l"])
        files, state = [], "only this user's crontab could be read"
        jobs += [j for j in (_cron_line(x, "self", False, run) for x in text.splitlines()) if j] if rc == 0 else []
    files += [(f, "etc", True) for f in [roots["etc"] + "/crontab"] + sorted(glob.glob(roots["etc"] + "/cron.d/*"))]
    for path, owner, with_user in files:
        if not os.path.isfile(path) or os.path.basename(path).startswith(".") or (with_user and not ours(path)):
            continue
        try:
            lines = read_file(path).decode("utf-8", "replace").splitlines()
        except OSError:
            state = f"{path} could not be read"
            continue
        jobs += [j for j in (_cron_line(x, owner, with_user, run) for x in lines) if j]
    for every in ("hourly", "daily", "weekly", "monthly"):
        for f in sorted(glob.glob(f"{roots['etc']}/cron.{every}/*")):
            if os.path.isfile(f) and not os.path.basename(f).startswith(".") and ours(f):
                name = os.path.basename(f)
                jobs.append({**_job("cron", name, every, "", "", run), "names": [name], "owner": "etc",
                             "scripts": [script_state(f, "", run)]})
    return jobs, state


# ------------------------------------------------------------------------------------------ systemd ------
class NoAnswer(Exception):
    pass


def _systemctl(ctl: list, args: list, run) -> str:
    """What it prints. Asked twice, because a machine that just woke can answer the first call too late."""
    for _ in range(2):
        rc, text = run([*ctl, *args, "--no-pager"])
        if rc in (0, 127):
            break
    if rc != 0:
        raise NoAnswer("absent" if rc == 127 else f"systemctl {args[0]} gave no answer (exit {rc})")
    return text


def _show(ctl: list, units: list, props: str, run) -> dict:
    """{unit: {property: value}} for the units, in one call."""
    out = {}
    for block in _systemctl(ctl, ["show", *units, "-p", "Id," + props], run).split("\n\n") if units else []:
        d = dict(x.split("=", 1) for x in block.splitlines() if "=" in x)
        if d.get("Id"):
            out[d["Id"]] = d
    return out


def _last_run(d: dict) -> dict:
    """The last run of a service, from what systemd keeps about it."""
    if d.get("LoadState", "loaded") != "loaded":
        return {"last": "failed", "detail": "its service is " + d["LoadState"]}
    if d.get("Result", "success") != "success" or d.get("ActiveState") == "failed":
        return {"last": "failed", "detail": f"{d.get('Result')} {d.get('ExecMainStatus', '')}".strip()}
    if d.get("ActiveState") in ("active", "activating"):
        return {"last": "running"}
    return {"last": "ok" if d.get("ExecMainExitTimestamp") else "never"}


def read_timers(ctl: list, kind: str, owner: str, run) -> list:
    # The first list names every unit file, the second every loaded unit: only there is a started x@y.timer named.
    names = {line.split()[0] for listing in ("list-unit-files", "list-units --all")
             for line in _systemctl(ctl, [*listing.split(), "--type=timer", "--no-legend", "--plain"], run).splitlines()
             if line.split() and not line.split()[0].endswith("@.timer")}
    timers = _show(ctl, sorted(names), "FragmentPath,Unit,ActiveState,TimersCalendar,TimersMonotonic", run)
    mine = {n: d for n, d in timers.items() if d.get("FragmentPath") and not n.startswith("snap.")
            and not d["FragmentPath"].startswith(PACKAGE_DIRS)}
    units = _show(ctl, sorted({d["Unit"] for d in mine.values() if d.get("Unit")}),
                  "LoadState,ActiveState,Result,ExecMainStatus,ExecMainExitTimestamp,ExecStart,WorkingDirectory", run)
    jobs = []
    for name, d in sorted(mine.items()):
        unit = units.get(d.get("Unit"), {})
        command = " ".join(re.findall(r"argv\[\]=(.*?) ; ignore_errors", unit.get("ExecStart", "")))
        when = " ".join(re.findall(r"(On\w+=[^;]*?) ;", d.get("TimersCalendar", "") + d.get("TimersMonotonic", "")))
        job = _job(kind, name[:-len(".timer")], when, command, unit.get("WorkingDirectory", ""), run, owner=owner)
        job.update(_last_run(unit) if unit else {"last": "failed", "detail": "it names no service"})
        if d.get("ActiveState") != "active":
            job["off"] = True
        jobs.append(job)
    return jobs


def read_system_timers(roots: dict, run) -> tuple:
    try:
        return read_timers(["systemctl"], "systemd", "root", run), "ok"
    except NoAnswer as exc:
        return [], str(exc)


def read_user_timers(roots: dict, run) -> tuple:
    jobs, bad = [], []
    homes = sorted(glob.glob(roots["homes"] + "/*")) + [roots["root_home"]]
    for home in homes:
        if not glob.glob(home + "/.config/systemd/user/*.timer"):
            continue
        user = os.path.basename(home)
        own = os.path.realpath(home) == os.path.realpath(os.path.expanduser("~"))
        try:
            jobs += read_timers(["systemctl", "--user"] + ([] if own else [f"--machine={user}@.host"]),
                                "user-timer", user, run)
        except NoAnswer as exc:
            bad.append(f"{user}: {exc}")
    return jobs, "; ".join(bad) or "ok"


# ------------------------------------------------------------------------------------- Windows tasks ------
TASKS_PS = r"""$ErrorActionPreference='Stop'; $o=@()
foreach($t in Get-ScheduledTask){ if($t.TaskPath -like '\Microsoft\*'){continue}
 $i=$t|Get-ScheduledTaskInfo
 $a=($t.Actions|%{ '"'+"$($_.Execute)".Trim('"')+'" '+$_.Arguments }) -join ' ; '
 $w=($t.Actions|%{ $_.WorkingDirectory }) -join ''
 $g=($t.Triggers|%{
  ($_.CimClass.CimClassName -replace 'MSFT_Task','')+' '+$_.StartBoundary+' '+$_.Repetition.Interval }) -join ', '
 $o+=[pscustomobject]@{n=$t.TaskName;s="$($t.State)";a=$a;w=$w;g=$g;r=[int64]$i.LastTaskResult} }
ConvertTo-Json -Compress -Depth 3 -InputObject @($o)"""
# Task Scheduler's own codes: running, never run, stopped by a person, a new start refused because one still runs
TASK_CODES = {0: "ok", 267009: "running", 267011: "never", 267014: "ok", 2147946720: "running"}


WSL_PS = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"


def _powershell(run) -> tuple:
    """(return code, what TASKS_PS prints): on Windows, or on the Windows host of the WSL guest this is."""
    argv = ["-NoProfile", "-NonInteractive", "-Command", TASKS_PS]
    if os.name == "nt":
        return run(["powershell.exe", *argv], timeout=90)
    got = (127, "")
    # A shell's own WSL_INTEROP can name a dead socket while another one answers, so every one is tried.
    for sock in [os.environ.get("WSL_INTEROP")] + sorted(glob.glob("/run/WSL/*_interop"), reverse=True):
        if sock:
            got = run(["env", f"WSL_INTEROP={sock}", WSL_PS, *argv], timeout=90)
            if got[0] == 0:
                break
    return got


def read_tasks(own: list, run) -> tuple:
    rc, text = _powershell(run)
    try:
        rows = json.loads(text)
    except ValueError:
        return [], f"Task Scheduler could not be read (exit {rc})", 0
    jobs, others = [], 0
    for r in rows:
        # a task without a trigger has no time of its own: somebody starts it
        if not r["g"].strip() or not any(fnmatch.fnmatch(r["n"].lower(), p.lower()) for p in own):
            others += 1
            continue
        # in quotes a Windows path may hold spaces; what holds an option is a command
        paths = [q for q in re.findall(r'"([^"]+)"', r["a"])
                 if q.lower().endswith(SUFFIXES) and not re.search(r"\s[-/]|[;=]", q)]
        paths += [p for p in script_paths(re.sub(r"[A-Za-z]:\\[^\s\"]*\.exe", " ", r["a"]))
                  if not any(q.endswith(p) for q in paths)]
        code = int(r["r"])
        job = {"kind": "task", "name": r["n"], "when": r["g"], "last": TASK_CODES.get(code, "failed"),
               "scripts": [script_state(p, r.get("w") or "", run) for p in paths]}
        job.update({"detail": f"last result {code}"} if job["last"] == "failed" else {})
        job.update({"off": True} if r["s"] == "Disabled" else {})
        jobs.append(job)
    return jobs, "ok", others


# ----------------------------------------------------------------------------------------- the reading ------
def read(ask: dict | None = None, roots: dict | None = None, run=run, now: _dt.datetime | None = None) -> dict:
    """The timed jobs of this machine. ask: {"tasks": [names], "stat": [files], "hash": [files]}."""
    ask, roots = ask or {}, roots or ROOTS
    out = {"schema": 1, "read_at": _iso(now or _now()), "system": "windows" if os.name == "nt" else "linux",
           "parts": {}, "jobs": [], "files": {}}
    if os.name == "nt" or os.path.exists(roots["wsl_host"]):       # a WSL guest answers for its Windows host too
        jobs, out["parts"]["task"], out["other_tasks"] = read_tasks(ask.get("tasks") or [], run)
        out["jobs"] += jobs
    if os.name != "nt":
        for part, reader in (("cron", read_cron), ("systemd", read_system_timers), ("user-timer", read_user_timers)):
            jobs, out["parts"][part] = reader(roots, run)
            out["jobs"] += jobs
    for f in ask.get("stat") or []:
        times = [os.stat(x).st_mtime for x in glob.glob(f)]
        out["files"][f] = {"written": _iso(_dt.datetime.fromtimestamp(max(times), _dt.timezone.utc))} if times \
            else {"gone": True}
    for f in ask.get("hash") or []:
        got = script_state(f, "", run)
        out["files"][f] = {"gone": True} if got["state"] == "gone" else {**out["files"].get(f, {}), **got}
    return out


# -------------------------------------------------------------------------------------------- the list ------
def _on(entry: dict, machine: str) -> bool:
    def hit(key):
        return any(fnmatch.fnmatch(machine.lower(), str(p).lower()) for p in entry.get(key) or [])
    return hit("where") and not hit("except")


def list_problems(listing) -> list:
    """What is wrong with the declared list. Empty = it can be used."""
    if not isinstance(listing, dict):
        return ["the list is not a mapping"]
    bad = [f"unknown section: {k}" for k in listing if k not in ("own_tasks", "machines", "jobs", "copies")]
    machines = listing.get("machines")
    if not isinstance(machines, dict) or not machines:
        return bad + ["machines: names no machine"]
    for name, m in machines.items():
        if not isinstance(m or {}, dict) or set(m or {}) - {"read_by", "max_age_hours", "unread", "note"}:
            bad.append(f"machine {name}: only read_by, max_age_hours, unread and note are known")
        elif "unread" in (m or {}) and not (isinstance(m["unread"], list) and m["unread"] and set(m["unread"]) <= set(KINDS)
                                            and m.get("note")):
            bad.append(f"machine {name}: unread names one or more of {', '.join(KINDS)}, and note says why")
        elif (m or {}).get("read_by") and m["read_by"] not in machines:
            bad.append(f"machine {name}: read_by names no machine of the list")
    seen = set()
    for e in listing.get("jobs") or []:
        n = e.get("name") if isinstance(e, dict) else None
        if not n or not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", str(n)) or n in seen:
            bad.append(f"job {n}: name must be kebab-case and unique")
            continue
        seen.add(n)
        extra = set(e) - {"name", "kind", "job", "where", "except", "when", "why", "ran", "checked_by", "shared",
                          "made_by", "disabled"}
        bad += [f"job {n}: unknown field {k}" for k in sorted(extra)]
        bad += [f"job {n}: {k} is missing" for k in ("job", "where", "when", "why") if not e.get(k)]
        if e.get("kind") not in KINDS:
            bad.append(f"job {n}: kind must be one of {', '.join(KINDS)}")
        ran = e.get("ran")
        if ran is not None and (not isinstance(ran, dict) or not ran.get("file") or not ran.get("within_hours")):
            bad.append(f"job {n}: ran needs file and within_hours")
        if e.get("kind") == "cron" and not e.get("disabled") and not ran and not e.get("checked_by"):
            bad.append(f"job {n}: cron keeps no result, so it needs ran or checked_by")
        if not any(_on(e, m) for m in machines):
            bad.append(f"job {n}: where names no machine of the list")
    for c in listing.get("copies") or []:
        if not isinstance(c, dict) or not all(c.get(k) for k in ("path", "shared", "where")):
            bad.append(f"copy {c}: needs path, shared and where")
    return bad


def ask_of(listing: dict, machine: str) -> dict:
    """What a reading of this machine has to look at beyond its jobs."""
    here = [e for e in listing.get("jobs") or [] if _on(e, machine)]
    return {"tasks": listing.get("own_tasks") or [],
            "stat": sorted({e["ran"]["file"] for e in here if e.get("ran")}),
            "hash": sorted({c["path"] for c in listing.get("copies") or [] if _on(c, machine)}
                           | {v for e in here for v in (e.get("shared") or {}).values() if v.startswith("/")})}


# ------------------------------------------------------------------------------------------- the judge ------
def _covers(entry: dict, job: dict) -> bool:
    names = job.get("names") or [job["name"]]
    return entry["kind"] == job["kind"] and any(fnmatch.fnmatch(n, entry["job"]) for n in names + [job["name"]])


def _script_findings(entry: dict, job: dict, files: dict, shared_sha) -> list:
    out = []
    for s in job.get("scripts") or []:
        path, state = s["path"], s["state"]
        copy, maker = ((entry.get(k) or {}).get(path) for k in ("shared", "made_by"))
        if state in ("gone", "unread"):
            out.append(f"{path} is gone" if state == "gone" else f"{path} could not be read")
        elif state == "git-changed":
            out.append(f"{path} differs from its git copy")
        elif state != "outside" or (maker and shared_sha(maker)):
            continue
        elif not copy:
            out.append(f"{path} has no shared copy")
        else:
            here = files.get(copy, {}) if copy.startswith("/") else {"sha256": shared_sha(copy), "state": "git"}
            if here.get("state") != "git" or here.get("sha256") != s.get("sha256"):
                out.append(f"{path} differs from {copy}")
    return out


def judge(listing: dict, readings: dict, shared_sha, now: _dt.datetime) -> list:
    """The findings over {machine: reading or None}: dicts of kind, machine, job and what."""
    out = []

    def add(kind, machine, job, what):
        out.append({"kind": kind, "machine": machine, "job": job, "what": what})

    entries, copies = listing.get("jobs") or [], listing.get("copies") or []
    for machine in sorted(set(readings) - set(listing["machines"])):
        add("unlisted", machine, "-", "the list does not name this machine")
    for machine, about in listing["machines"].items():
        got = readings.get(machine)
        read_at = _parse((got or {}).get("read_at"))
        if got is None or read_at is None:
            add("not-read", machine, "-", "no reading")
            continue
        if (now - read_at).total_seconds() > 3600 * float((about or {}).get("max_age_hours") or DEFAULT_MAX_AGE_HOURS):
            add("not-read", machine, "-", "the last reading is too old")
        blind = {p for p, state in got["parts"].items() if state not in ("ok", "absent")}
        for part in sorted(blind - set((about or {}).get("unread") or [])):
            add("not-read", machine, part, got["parts"][part])
        here, met = [e for e in entries if _on(e, machine)], set()
        for job in got["jobs"]:
            mine = [e for e in here if _covers(e, job)]
            met |= {e["name"] for e in mine if not job.get("off")}
            if job.get("off"):
                continue
            if not mine:
                add("unlisted", machine, job["name"], f"a {job['kind']} job the list does not name ({job['when']})")
                continue
            entry = mine[0]
            if entry.get("disabled"):
                add("missing", machine, entry["name"], "it is listed as disabled, and it is on")
                continue
            for what in _script_findings(entry, job, got["files"], shared_sha):
                add("script", machine, entry["name"], what)
            if job["last"] == "failed":
                add("failed", machine, entry["name"], f"the last run failed: {job.get('detail', '')}")
        for e in here:
            if e["name"] not in met and not e.get("disabled") and e["kind"] not in blind:
                add("missing", machine, e["name"], f"no {e['kind']} job {e['job']} runs here")
            ran = e.get("ran") or {}
            rec = got["files"].get(ran.get("file"))
            if rec and e["name"] in met:
                written = _parse(rec.get("written"))
                if written is None:
                    add("failed", machine, e["name"], f"no run record {ran['file']}")
                elif (read_at - written).total_seconds() > 3600 * float(ran["within_hours"]):
                    add("failed", machine, e["name"], f"no run wrote {ran['file']} within {ran['within_hours']} h")
        for c in copies:
            rec = got["files"].get(c["path"]) if _on(c, machine) else None
            if rec and rec.get("sha256", "") != shared_sha(c["shared"]):
                add("script", machine, c["path"], "is gone" if rec.get("gone") else f"differs from {c['shared']}")
    return out


def summary(listing: dict, readings: dict, findings: list) -> dict:
    """What a monitor posts: fixed words and names, so the same state reads the same every time."""
    counts = {k: sum(f["kind"] == k for f in findings) for k in ("unlisted", "missing", "script", "failed", "not-read")}
    read_ok = [m for m in listing["machines"] if readings.get(m) and
               not any(f["machine"] == m and f["kind"] == "not-read" for f in findings)]
    unread = {m: a["unread"] for m, a in listing["machines"].items() if (a or {}).get("unread")}
    return {"verdict": "ALERT" if findings else "PASS", "machines": len(listing["machines"]), "read": len(read_ok),
            "findings": len(findings), "counts": counts, "machines_read": read_ok, "unread": unread,
            "reason": "; ".join(f"{f['kind']} {f['machine']} {f['job']}" for f in findings) or "nothing found"}


# ---------------------------------------------------------------------------- this checkout and its store ------
def _world() -> Path:
    if SCRIPT_DIR is None:
        raise RuntimeError("this command needs a checkout: only read works from stdin")
    if str(SCRIPT_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPT_DIR))
    from _paths import WORLD_DIR
    if not WORLD_DIR:
        raise RuntimeError("this checkout has no world directory")
    return Path(WORLD_DIR)


def load_listing(path: str | None = None):
    """The declared list, or None when this world has none. Raises ValueError when it cannot be used."""
    import yaml
    p = Path(path) if path else _world() / "conventions" / "timed-jobs.yaml"
    if not p.is_file():
        return None
    try:
        listing = yaml.safe_load(p.read_text("utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"{p.name}: {exc}") from exc
    bad = list_problems(listing)
    if bad:
        raise ValueError(f"{p.name}: " + "; ".join(bad))
    return listing


def machine_name() -> str:
    """This machine as the storage backend names it (MACHINE_ID in .env.local), else its hostname. The backend is asked
    because a process started by a hook or a timer has no MACHINE_ID in its environment."""
    _world()
    from storage_backend import get_backend
    return (getattr(get_backend(), "machine_id", None) or os.environ.get("MACHINE_ID") or "").strip() \
        or socket.gethostname()


def reading_file(machine: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}", machine):
        raise ValueError(f"not a machine name: {machine!r}")
    return _world() / "telemetry" / "timed-jobs" / f"{machine}.json"


def store(machine: str, reading: dict) -> Path:
    if reading.get("schema") != 1 or not isinstance(reading.get("jobs"), list) or not _parse(reading.get("read_at")):
        raise ValueError("this is not a reading")
    path = reading_file(machine)
    from storage_backend import get_backend
    get_backend().write_text(str(path), json.dumps({**reading, "machine": machine}, indent=1, sort_keys=True) + "\n")
    return path


def load_readings(machines) -> dict:
    """{machine: reading}, from the store of record; None when it holds none. Raises when the store cannot be read."""
    base = _world() / "telemetry" / "timed-jobs"
    from storage_backend import get_backend
    backend, out = get_backend(), {m: None for m in machines}
    try:
        names = backend.list_dir(str(base))
    except FileNotFoundError:
        names = []
    for name in names:
        name = re.split(r"[\\/]", str(name))[-1]
        if name.endswith(".json"):
            out[name[:-len(".json")]] = json.loads(backend.read_authoritative_bytes(str(base / name)).decode("utf-8"))
    return out


def shared_sha(rel: str) -> str | None:
    base = SCRIPT_DIR.parent.parent if rel.startswith("core/") else _world()
    try:
        return _sha((base / rel).read_bytes())
    except OSError:
        return None


# ------------------------------------------------------------------------------------------------- CLI ------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("command", choices=("read", "reads", "ask", "store", "judge"))
    ap.add_argument("--store", action="store_true", help="read: keep the reading in the shared store")
    ap.add_argument("--ask", help="read: what to look at, as JSON (default: what the list says)")
    ap.add_argument("--machine", help="the machine (default: this one)")
    ap.add_argument("--list", dest="listing", help="another list than world/conventions/timed-jobs.yaml")
    ap.add_argument("--json", action="store_true", help="judge: one JSON line and nothing else")
    a = ap.parse_args(argv)
    try:
        if a.command == "read" and a.ask is not None:
            reading = read(json.loads(a.ask))
        else:
            machine = a.machine or machine_name()
            listing = load_listing(a.listing)
            if listing is None:
                print(json.dumps({"verdict": "NO_LIST", "reason": "this world has no timed-jobs.yaml"}))
                return 0
            if a.command == "reads":
                print("\n".join(m for m, d in listing["machines"].items() if (d or {}).get("read_by") == machine))
                return 0
            if a.command == "ask":
                print(json.dumps(ask_of(listing, machine)))
                return 0
            if a.command == "store":
                print(json.dumps({"stored": store(machine, json.load(sys.stdin)).name}))
                return 0
            if a.command == "judge":
                readings = load_readings(listing["machines"])
                findings = judge(listing, readings, shared_sha, _now())
                got = summary(listing, readings, findings)
                if a.json:
                    print(json.dumps(got))
                else:
                    for f in findings:
                        print(f"{f['kind']:9} {f['machine']:18} {f['job']:32} {f['what']}")
                    print(f"{got['verdict']}: {got['read']} of {got['machines']} machines read, "
                          f"{got['findings']} findings. Read: {', '.join(got['machines_read']) or 'none'}"
                          + "".join(f". Not read on {m}, as the list says: {', '.join(k)}" for m, k in got["unread"].items()))
                return 1 if findings else 0
            reading = read(ask_of(listing, machine))
        if a.store:
            machine = a.machine or machine_name()
            store(machine, reading)
            failed = [j["name"] for j in reading["jobs"] if j["last"] == "failed"]
            print(json.dumps({"verdict": "ok", "machine": machine, "jobs": len(reading["jobs"]),
                              "failed": failed, "parts": reading["parts"]}))
        else:
            print(json.dumps(reading))
        return 0
    except Exception as exc:
        print(json.dumps({"verdict": "NO_SIGNAL", "reason": f"{type(exc).__name__}: {exc}"[:400]}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
