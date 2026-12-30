#!/usr/bin/env python3
"""world-jobs-tick.py: the wall-clock scheduler for the scripts a world registers (, unit U4).

WHAT IT IS. One call per loop pass (iteration-close.sh for the reducer, worker-cycle-preamble.sh for every
worker pass) that decides which of the world's registered jobs are due on THIS box and spawns each one
detached. A job is a script under world/scripts/ named in world/config/tick-jobs.yaml, with its own interval.
The framework never learns what a job does: this file decides WHEN, runs the script with the argv the world
wrote, and records what came back. Whatever a job must hold fleet-wide (a lease, a claim) it holds itself. A
tick on every box is what lets a job outlive the loss of any one box or session.

THE FRAMEWORK'S OWN JOBS (g-306-710). core/config/core-tick-jobs.yaml takes the same entries, with scripts under
core/scripts/, and ships with the framework, so a box that runs any loop ticks them with no world edit. A job that
changes what every box does ships OFF (`enabled: false`). A world turns it on, and says where, with an entry of the
same name and no `script`: that ADJUSTS the framework's job, the keys it gives replacing the framework's and the
rest standing. An entry that gives a `script` replaces the job outright. An optional `boxes` key pins a job to the
boxes it names (case and punctuation ignored): the way to try a cadence on one box before it is every box's. Box
names belong in the world's entry, never in a framework file.

WHY A TICK OF ITS OWN. Recurring work belongs in a framework tick, never an OS scheduler entry and never a
fleet-shared recurring goal alone (guard-7851): a scheduler entry outlives the agents it serves, and a
recurring goal runs only where a session claims it, behind the goal scorer. housekeeping-tick.py is the
box-level home for hygiene, but its outer gate is hours and its record is compared tick to tick by lanes a job
every few minutes would distort, so this is a sibling in the shape of commons-lane-tick.py.

THE REGISTRY (world/config/tick-jobs.yaml, read through _world_config; absent or empty = inert):
  jobs:
    - name: widget-sync          # kebab-case, unique
      script: widget_sync.py     # relative to world/scripts/; ends in .py or .sh
      args: [run, --quiet]       # argv after the script: strings only, never a shell line
      interval_minutes: 15       # wall-clock minutes between STARTS on this box (1..10080)
      timeout_s: 600             # the run is killed after this long (10..3600; default 600)
      agents: [agent-a]          # optional: run only when the bound agent is listed
      boxes: [box-a]            # optional: run only on a listed box (cold_snapshot.box_name; case and punctuation ignored)
      platforms: [linux]        # optional: run only on a listed platform (sys.platform: linux, win32, darwin)
      enabled: true              # optional (default true)
A bad entry is skipped and named on stderr once; its neighbours still run. A wrong type is an error, never a
default, and an unknown key is an error (a misspelt key must not become a silent default). The file is held to
the same rule: content the loader cannot use, or a top-level key other than "jobs", is a named problem and
never reads as "no jobs".

FILES. core/logs/ is gitignored and outside every governed root, so all of it is box-local:
  core/logs/world-jobs-tick/<job>.json  one state file per job (last_start, running_since, last_end, ...)
  core/logs/world-jobs-tick.jsonl       one record per run: verdict, rc, seconds, output byte COUNTS. A job's
                                        output is never logged (it can carry a credential); --show-output prints it

CLI
  --tick [--source TAG]  decide, claim (stamp BEFORE the spawn), spawn each due job's run detached, exit 0
  --tick --job NAME      a narrowed tick: only NAME is decided and started, through every gate (for a cron line
                         that serves one job); a name with no usable entry is one stderr line and starts nothing
  --run --job NAME       execute one job synchronously (spawned by --tick) and record its verdict;
                         --show-output also prints the job's own stdout and stderr (never logged)
  --validate             dry-parse the script args of every registered job whose script reads the WJT_VALIDATE
                         sentinel (it parses, then exits 0 before any side effect); a job whose script does not is
                         named and NOT run. Exits non-zero on a refusal; run it BEFORE a registry edit lands
  --force                with --tick: skip the interval gate (every other gate stays)
  --dry-run              with --tick: print the decisions; stamp and spawn nothing
  --status [--json]      this box's state per job

FAIL-OPEN: any error is one stderr line and exit 0; the loop never waits on a job.
The WHY and the trust model: core/config/conventions/world-tick-jobs.md.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import NamedTuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

PROJECT_ROOT = SCRIPT_DIR.parent.parent

try:
    from _paths import WORLD_DIR
except Exception:                                    # satellite / test boxes
    WORLD_DIR = None

from _dt import parse_naive_iso  # shared tolerant naive-ISO parse

REGISTRY = "tick-jobs"                  # world/config/tick-jobs.yaml
STATE_DIRNAME = "world-jobs-tick"
_FALLBACK = "_registry_fell_back"       # the default handed to the loader, so its fallback is recognisable
LEDGER_NAME = "world-jobs-tick.jsonl"
CORE_REGISTRY_NAME = "core-tick-jobs.yaml"   # core/config/: the framework's own jobs (scripts under core/scripts/)
CORE_WHERE = "core/scripts"                   # where a framework job's script must live, as the problems say it
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
JOB_KEYS = frozenset({"name", "script", "args", "interval_minutes", "timeout_s", "agents", "boxes", "platforms", "enabled"})
# The `platforms` filter's vocabulary: the sys.platform values a box reports (linux, win32, darwin). A job a world
# registers that needs a platform's own module (fcntl.flock, a POSIX-only shell tool) names the platform it runs on,
# and every other box stands it down visibly instead of failing at import on every pass ().
PLATFORM_KEYS = frozenset({"darwin", "linux", "win32"})
INTERVAL_MIN, INTERVAL_MAX = 1, 10080
TIMEOUT_DEFAULT, TIMEOUT_MIN, TIMEOUT_MAX = 600, 10, 3600
# A run that began longer ago than its own timeout plus this margin is dead, whatever the state says.
STALE_MARGIN_S = 300
# A job whose last N runs all failed is named in every tick's one line, which the worker preamble prints.
FAILING_AFTER = 3
# The ledger is a box-local sink with no other bound: past this size keep the newest records only.
LEDGER_MAX_BYTES, LEDGER_KEEP_LINES = 262144, 500


class Job(NamedTuple):
    name: str
    script: Path
    args: tuple
    interval_minutes: float
    timeout_s: int
    agents: tuple | None
    enabled: bool
    boxes: tuple | None = None
    platforms: tuple | None = None


class Result(NamedTuple):
    rc: int | None          # None: the process never ran, or was killed on the timeout
    out: str
    err: str
    timed_out: bool


# ------------------------------------------------------------------------------ paths and time ------
def _now() -> _dt.datetime:
    return _dt.datetime.now()


def _iso(when: _dt.datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%S")


def state_dir() -> Path:
    env = os.environ.get("WJT_STATE_DIR")
    return Path(env) if env else SCRIPT_DIR.parent / "logs" / STATE_DIRNAME


def ledger_path() -> Path:
    env = os.environ.get("WJT_LEDGER_PATH")
    return Path(env) if env else SCRIPT_DIR.parent / "logs" / LEDGER_NAME


def scripts_dir() -> Path | None:
    return Path(WORLD_DIR) / "scripts" if WORLD_DIR else None


def _state_file(name: str) -> Path:
    return state_dir() / f"{name}.json"


# ------------------------------------------------------------------------------------ the registry ------
def _box_key(name: str) -> str:
    """A box name as the `boxes` filter compares it: lower case, letters and digits only, so box-a, BOXA and box_a are
    one box. Empty for a name with neither."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _resolve_script(rel, sdir: Path | None, where: str = "world/scripts"):
    """(resolved path, None) or (None, why). The path must name a file INSIDE the directory its registry owns
    (world/scripts for the world's, core/scripts for the framework's): a registry is hot-edited, so it may only
    point at scripts already carried there, never at an arbitrary file."""
    if not isinstance(rel, str) or not rel:
        return None, "script is missing"
    if "\\" in rel or rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
        return None, "script must be a relative path with forward slashes"
    if any(part in ("", ".", "..") for part in rel.split("/")):
        return None, "script must not contain empty, '.' or '..' parts"
    if Path(rel).suffix not in (".py", ".sh"):
        return None, "script must end in .py or .sh"
    if sdir is None:
        return None, "the world's scripts directory is not resolvable"
    try:
        real = (sdir / rel).resolve(strict=True)
        root = sdir.resolve(strict=True)
    except (OSError, RuntimeError):
        return None, f"script {rel} does not exist under {where}"
    if root not in real.parents or not real.is_file():
        return None, f"script {rel} is not a file inside {where}"
    return real, None


def _parse_job(ent, sdir: Path | None, where: str = "world/scripts"):
    """(Job, None) or (None, why)."""
    if not isinstance(ent, dict):
        return None, "not a mapping"
    extra = sorted(str(k) for k in ent if k not in JOB_KEYS)
    if extra:
        return None, "unknown key(s): " + ", ".join(extra)
    name = ent.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        return None, "name must be kebab-case (a-z, 0-9, hyphen), 1-63 characters"
    script, why = _resolve_script(ent.get("script"), sdir, where)
    if why:
        return None, why
    args = ent.get("args", [])
    if not isinstance(args, list) or not all(isinstance(a, str) and "\0" not in a for a in args):
        return None, "args must be a list of strings"
    every = ent.get("interval_minutes")
    if isinstance(every, bool) or not isinstance(every, (int, float)) or not INTERVAL_MIN <= every <= INTERVAL_MAX:
        return None, f"interval_minutes must be a number from {INTERVAL_MIN} to {INTERVAL_MAX}"
    timeout = ent.get("timeout_s", TIMEOUT_DEFAULT)
    if not isinstance(timeout, int) or not TIMEOUT_MIN <= timeout <= TIMEOUT_MAX:
        return None, f"timeout_s must be an integer from {TIMEOUT_MIN} to {TIMEOUT_MAX}"
    agents = ent.get("agents")
    if agents is not None:
        if not isinstance(agents, list) or not agents or not all(isinstance(a, str) and a.strip() for a in agents):
            return None, "agents must be a non-empty list of agent names"
        agents = tuple(a.strip().lower() for a in agents)
    boxes = ent.get("boxes")
    if boxes is not None:
        if not isinstance(boxes, list) or not boxes or not all(isinstance(b, str) and _box_key(b) for b in boxes):
            return None, "boxes must be a non-empty list of box names"
        boxes = tuple(_box_key(b) for b in boxes)
    platforms = ent.get("platforms")
    if platforms is not None:
        if not isinstance(platforms, list) or not platforms or not all(
                isinstance(p, str) and p.strip().lower() in PLATFORM_KEYS for p in platforms):
            return None, "platforms must be a non-empty list of " + ", ".join(sorted(PLATFORM_KEYS))
        platforms = tuple(p.strip().lower() for p in platforms)
    enabled = ent.get("enabled", True)
    if not isinstance(enabled, bool):
        return None, "enabled must be true or false"
    return Job(name, script, tuple(args), float(every), timeout, agents, enabled, boxes, platforms), None


def parse_jobs(cfg, sdir: Path | None, where: str = "world/scripts", inherit: dict | None = None):
    """(jobs, problems) from the registry's parsed YAML. One bad entry never takes its neighbours down. `inherit` maps a
    framework job's name to its entry: an entry that names one and gives no `script` ADJUSTS that job, the keys it gives
    replacing the framework's, and is read against core/scripts, where the script lives."""
    cfg = cfg if isinstance(cfg, dict) else {}
    problems = []
    extra = sorted(str(k) for k in cfg if k != "jobs")
    if extra:                                # a misspelt "jobs:" must not read as "no jobs"
        problems.append("unknown top-level key(s): " + ", ".join(extra))
    raw = cfg.get("jobs")
    if raw is None:
        return [], problems
    if not isinstance(raw, list):
        return [], problems + ["jobs is not a list"]
    jobs, seen = [], set()
    for i, ent in enumerate(raw):
        label = f"job {ent['name']!r}" if isinstance(ent, dict) and isinstance(ent.get("name"), str) else f"jobs[{i}]"
        name = ent.get("name") if isinstance(ent, dict) else None
        base = inherit.get(name) if inherit and isinstance(name, str) and "script" not in ent else None
        if base is not None:                     # no script, and a framework job of this name: adjust that job
            job, why = _parse_job({**base, **ent}, SCRIPT_DIR, CORE_WHERE)
        else:
            job, why = _parse_job(ent, sdir, where)
        if why:
            problems.append(f"{label}: {why}")
        elif job.name in seen:
            problems.append(f"{label}: duplicate name")
        else:
            seen.add(job.name)
            jobs.append(job)
    return jobs, problems


def _unusable_registry() -> list:
    """The loader answers an absent file and a file it could not use with the SAME default, so tell them
    apart here: a registry that has content and still fell back is a typo that silently stops every job."""
    if WORLD_DIR is None:
        return []
    path = Path(WORLD_DIR) / "config" / f"{REGISTRY}.yaml"
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []                            # absent: inert by design
    if any(ln.strip() and not ln.lstrip().startswith("#") for ln in lines):
        return [f"{REGISTRY}.yaml has content but is not a readable mapping (a YAML error, or a top-level list)"]
    return []


def load_world_jobs(inherit=None):
    """(jobs, problems) from the world's registry (`inherit`: see parse_jobs). Never raises: a registry that cannot be
    read is no jobs and one problem."""
    try:
        from _world_config import load_world_config
        cfg = load_world_config(REGISTRY, default={_FALLBACK: True})
    except Exception as exc:
        return [], [f"registry unreadable: {type(exc).__name__}: {exc}"]
    if cfg.get(_FALLBACK):
        return [], _unusable_registry()
    return parse_jobs(cfg, scripts_dir(), inherit=inherit)


def core_registry_path() -> Path:
    env = os.environ.get("WJT_CORE_REGISTRY")
    return Path(env) if env else SCRIPT_DIR.parent / "config" / CORE_REGISTRY_NAME


def load_core():
    """(entries by name, jobs, problems) from the framework's own registry, core/config/core-tick-jobs.yaml, whose
    scripts live under core/scripts/. Never raises. An absent file is nothing and no problem (a satellite box may not
    carry one); a file it cannot use is ONE named problem, never a silent "no jobs". The entries are what a world entry
    with no `script` adjusts."""
    path = core_registry_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, [], []
    except OSError as exc:
        return {}, [], [f"core registry unreadable: {type(exc).__name__}"]
    try:
        import yaml
        cfg = yaml.safe_load(text)
    except Exception as exc:
        return {}, [], [f"core registry could not be parsed: {type(exc).__name__}"]
    if cfg is None:
        return {}, [], []
    if not isinstance(cfg, dict):
        return {}, [], ["core registry is not a mapping"]
    jobs, problems = parse_jobs(cfg, SCRIPT_DIR, CORE_WHERE)
    entries = {}
    for ent in cfg["jobs"] if isinstance(cfg.get("jobs"), list) else []:
        if isinstance(ent, dict) and isinstance(ent.get("name"), str):
            entries.setdefault(ent["name"], ent)
    return entries, jobs, [f"core registry: {p}" for p in problems]


def load_jobs():
    """(jobs, problems): the world's jobs, then the framework's. A name both define is the world's: an entry with a
    `script` replaces the framework's job outright, one without adjusts it (see parse_jobs), so a bad adjusting entry
    leaves the framework's job as shipped. Never raises."""
    entries, core_jobs, core_problems = load_core()
    world_jobs, problems = load_world_jobs(entries)
    taken = {j.name for j in world_jobs}
    return world_jobs + [j for j in core_jobs if j.name not in taken], problems + core_problems


# ---------------------------------------------------------------------------------------- state ------
def load_state(path: Path) -> dict:
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
    except Exception:
        pass
    return {}


def save_state(path: Path, state: dict) -> bool:
    """Atomic tmp+replace. True when the state reached the disk: a claim that was not saved holds nothing off."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(path)
        return True
    except Exception as exc:
        print(f"[world-jobs-tick] state save failed: {exc}", file=sys.stderr)
        return False


def append_record(path: Path, record: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n")
        if path.stat().st_size > LEDGER_MAX_BYTES:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            tmp = path.with_suffix(".tmp")
            tmp.write_text("\n".join(lines[-LEDGER_KEEP_LINES:]) + "\n", encoding="utf-8")
            tmp.replace(path)
    except Exception as exc:
        print(f"[world-jobs-tick] log append failed: {exc}", file=sys.stderr)


# ------------------------------------------------------------------------------------ the decision ------
def decide(job: Job, state: dict, agent: str, now: _dt.datetime, force: bool = False, box: str = "",
           platform: str | None = None):
    """(due, reason). Cheapest gate first; --force skips the interval and nothing else."""
    if not job.enabled:
        return False, "disabled"
    if job.agents is not None:
        if not agent:
            return False, "not-applicable-unbound"
        if agent.lower() not in job.agents:
            return False, "other-agent"
    if job.platforms is not None:            # a job that needs a platform's own module stands down on every other one
        p = _platform_key() if platform is None else (platform or "").strip().lower()
        if p not in job.platforms:
            return False, "other-platform"
    if job.boxes is not None:                # a job pinned to boxes stands down where this box cannot be named
        if not _box_key(box):
            return False, "not-applicable-unknown-box"
        if _box_key(box) not in job.boxes:
            return False, "other-box"
    since = parse_naive_iso(state.get("running_since"))
    if since is not None and (now - since).total_seconds() < job.timeout_s + STALE_MARGIN_S:
        return False, "already-running"
    last = parse_naive_iso(state.get("last_start"))
    if not force and last is not None and (now - last).total_seconds() < job.interval_minutes * 60:
        return False, "not-due"
    return True, "due"          # no stamp, or an unreadable one: run rather than wedge forever


def failing(jobs, states: dict) -> list:
    out = []
    for j in jobs:
        s = states.get(j.name) or {}
        n = s.get("consecutive_failures")
        if isinstance(n, int) and n >= FAILING_AFTER:
            out.append({"job": j.name, "consecutive_failures": n, "last_verdict": s.get("last_verdict"),
                        "last_rc": s.get("last_rc"), "last_end": s.get("last_end")})
    return out


def _platform_key() -> str:
    """This box's platform as the `platforms` filter compares it: sys.platform, lower cased (linux, win32, darwin)."""
    return (sys.platform or "").strip().lower()


def _this_box() -> str:
    """This box as its report files name it (cold_snapshot.box_name: MACHINE_ID, else the hostname), or "" when that
    cannot be read. Asked only when a job carries `boxes`; "" makes such a job stand down, never run anywhere."""
    try:
        from cold_snapshot import box_name
        return box_name()
    except Exception:
        return ""


def _spawn(job_name: str, source: str) -> bool:
    kwargs: dict = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "stdin": subprocess.DEVNULL,
                    "cwd": str(PROJECT_ROOT)}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000 | 0x00000200      # NO_WINDOW | NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen([sys.executable, str(SCRIPT_DIR / "world-jobs-tick.py"), "--run", "--job", job_name,
                          "--source", source], **kwargs)
        return True
    except Exception as exc:
        print(f"[world-jobs-tick] could not spawn {job_name}: {type(exc).__name__}: {exc}", file=sys.stderr)
        return False


def _under_pytest() -> bool:
    """A test that did not ask for this tick must never start a registered job of the real world: the
    preamble and close tests execute the scripts that call it. A test that wants the tick sets WJT_ALLOW."""
    return bool(os.environ.get("PYTEST_CURRENT_TEST")) and not os.environ.get("WJT_ALLOW")


def do_tick(args) -> int:
    if _under_pytest():
        return 0
    now = _now()
    agent = os.environ.get("MIND_AGENT") or ""
    jobs, problems = load_jobs()
    if args.job:                             # a narrowed tick: one job, through every gate (a cron line that serves
        jobs = [j for j in jobs if j.name == args.job]                 # one job must not start the others)
        if not jobs:
            print(f"[world-jobs-tick] WARN: --job {args.job}: no usable registry entry has that name", file=sys.stderr)
    states = {j.name: load_state(_state_file(j.name)) for j in jobs}
    box = _this_box() if any(j.boxes for j in jobs) else ""
    decisions = [(j, *decide(j, states[j.name], agent, now, args.force, box, _platform_key())) for j in jobs]
    if args.dry_run:                         # writes NOTHING: not a stamp, not the once-only warning below
        for p in problems:
            print(f"[world-jobs-tick] WARN: {p}; that entry does not run", file=sys.stderr)
        print(json.dumps({"op": "world-jobs-tick", "problems": problems,
                          "decisions": [{"job": j.name, "due": d, "reason": w} for j, d, w in decisions]}))
        return 0
    reg = _state_file("_registry")
    known = load_state(reg).get("problems") or []
    if problems != known:                    # name each bad entry once, not on every pass
        for p in problems:
            if p not in known:
                print(f"[world-jobs-tick] WARN: {p}; that entry does not run", file=sys.stderr)
        save_state(reg, {"problems": problems, "at": _iso(now)})
    spawned = []
    for j, due, _why in decisions:
        if not due:
            continue
        st = states[j.name]
        # Claim FIRST, then spawn: a crash after the stamp waits one interval, and a run that never reports
        # leaves running_since, which goes stale on its own (STALE_MARGIN_S).
        st.update(last_start=_iso(now), running_since=_iso(now), last_source=args.source)
        if not save_state(_state_file(j.name), st):
            print(f"[world-jobs-tick] WARN: the claim for {j.name} could not be saved, so no run is started",
                  file=sys.stderr)
            continue
        if _spawn(j.name, args.source):
            spawned.append(j.name)
            continue
        st.pop("running_since", None)
        st.update(last_end=_iso(now), last_verdict="spawn-error", last_rc=None)
        st["consecutive_failures"] = int(st.get("consecutive_failures") or 0) + 1
        save_state(_state_file(j.name), st)
    note: dict = {}
    if spawned:
        note["spawned"] = spawned
    bad = failing(jobs, states)
    if bad:
        note["failing"] = bad
    if problems:
        note["problems"] = [p[:160] for p in problems[:3]]
    if note:
        print(json.dumps({"op": "world-jobs-tick", **note}))
    return 0


# ---------------------------------------------------------------------------------------- the run ------
def command_for(job: Job) -> list:
    if job.script.suffix == ".sh":
        from _runtime_bash import bash_cmd          # guard-580: never a bare "bash" argv
        return list(bash_cmd(str(job.script), *job.args))
    return [sys.executable, str(job.script), *job.args]


def _kill_group(proc) -> None:
    try:
        if os.name == "nt":
            proc.kill()
        else:
            os.killpg(proc.pid, signal.SIGKILL)         # the child leads its own session, so this is its tree
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def execute(cmd: list, timeout_s: int) -> Result:
    """One job process. Never raises: a call that could not run is a Result with rc None."""
    kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE,
                    "text": True, "encoding": "utf-8", "errors": "replace", "cwd": str(PROJECT_ROOT)}
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000200            # CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(cmd, **kwargs)
    except Exception as exc:
        return Result(None, "", f"{type(exc).__name__}: {exc}", False)
    try:
        out, err = proc.communicate(timeout=timeout_s)
        return Result(proc.returncode, out or "", err or "", False)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        try:
            out, err = proc.communicate(timeout=10)
        except Exception:
            out = err = ""
        return Result(None, out or "", err or "", True)


def verdict_of(res: Result) -> str:
    if res.timed_out:
        return "timeout"
    if res.rc is None:
        return "spawn-error"
    return "ok" if res.rc == 0 else "failed"


def do_run(job_name: str, source: str, show_output: bool = False) -> dict:
    started = time.time()
    agent = os.environ.get("MIND_AGENT") or ""
    jobs, _problems = load_jobs()
    job = next((j for j in jobs if j.name == job_name), None)
    if job is None:
        res = Result(None, "", "the job is not in the registry (removed or invalid since the tick)", False)
        verdict = "not-found"
    else:
        res = execute(command_for(job), job.timeout_s)
        verdict = verdict_of(res)
    ended = _now()
    record = {"ts": _iso(ended), "op": "run", "job": job_name, "source": source, "agent": agent or "unbound",
              "verdict": verdict, "rc": res.rc, "duration_s": round(time.time() - started, 2),
              "out_bytes": len(res.out.encode()), "err_bytes": len(res.err.encode())}
    path = _state_file(job_name)
    st = load_state(path)
    st.pop("running_since", None)
    st.update(last_end=record["ts"], last_verdict=verdict, last_rc=res.rc, last_duration_s=record["duration_s"])
    st["runs"] = int(st.get("runs") or 0) + 1
    st["consecutive_failures"] = 0 if verdict == "ok" else int(st.get("consecutive_failures") or 0) + 1
    save_state(path, st)                    # the verdict lands AFTER the effect, from what the run returned
    append_record(ledger_path(), record)
    if verdict != "ok":
        print(f"[world-jobs-tick] WARN: {job_name} verdict={verdict} rc={res.rc}", file=sys.stderr)
    if show_output:                          # the one place a job's output is shown: to the caller, never to a log
        sys.stdout.write(res.out)
        sys.stderr.write(res.err)
    return record


def do_validate(args) -> int:
    """--validate: dry-parse the script argument parser of each registered job BEFORE a registry edit lands.

    A registry edit reaches every box's tick runner within about two minutes, so a refused argv would otherwise
    be discovered only by a failed run on each box. This mode runs the registry's argv under a parse-only
    sentinel (WJT_VALIDATE=1) and a short timeout, so a script's own argparse layer refuses a bad flag pair
    (e.g. --batch-merge + --batch-plan in dev_sequencer_job.py). Only a script that opts in is run: it names
    WJT_VALIDATE and, on seeing it, parses its argv and exits 0 before any side effect. A script that does not
    name it would run for real under the sentinel, so it is reported as not validatable and is never started.
    Exit 0 when no entry is refused; exit 1 with one line per refusal when any entry is refused.
    """
    jobs, problems = load_jobs()
    if problems:
        for p in problems:
            print(f"[world-jobs-tick] VALIDATE PROBLEM: {p}", file=sys.stderr)
        return 1
    if not jobs:
        print("[world-jobs-tick] VALIDATE: no jobs registered (world/config/tick-jobs.yaml and core/config/core-tick-jobs.yaml are absent or empty)")
        return 0
    refused, skipped = [], []
    for job in jobs:
        try:
            opted_in = "WJT_VALIDATE" in job.script.read_text(encoding="utf-8", errors="replace")
        except OSError:
            opted_in = False
        if not opted_in:
            skipped.append(job.name)
            continue
        # Build the command exactly as do_run would, but under the parse-only sentinel.
        cmd = command_for(job)
        env = os.environ.copy()
        env["WJT_VALIDATE"] = "1"
        # A parse-only dry-run is fast; 30 s is generous for argparse and leaves no room for a hang.
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, env=env,
                                  stdin=subprocess.DEVNULL, cwd=str(PROJECT_ROOT))
        except subprocess.TimeoutExpired:
            refused.append(f"{job.name}: parse did not finish within 30 s (possible side effect or hang)")
            continue
        except Exception as exc:
            refused.append(f"{job.name}: could not run the script ({type(exc).__name__}: {exc})")
            continue
        if proc.returncode != 0:
            # argparse errors exit 2; a job may exit any non-zero code on a refusal. The usage banner is the
            # first line; the meaningful `error: ...` message is the LAST line of stderr.
            err_lines = [ln for ln in proc.stderr.strip().splitlines() if ln.strip()]
            first_err = err_lines[-1] if err_lines else "(no stderr)"
            refused.append(f"{job.name}: argv refused (rc {proc.returncode}): {first_err}")
    for name in skipped:
        print(f"[world-jobs-tick] VALIDATE NOT VALIDATABLE: {name}: its script does not read WJT_VALIDATE, "
              "so it was not run and its argv is not checked")
    if refused:
        for r in refused:
            print(f"[world-jobs-tick] VALIDATE REFUSED: {r}", file=sys.stderr)
        return 1
    if skipped:
        print(f"[world-jobs-tick] VALIDATE: {len(jobs) - len(skipped)} of {len(jobs)} registered job(s) parse OK; "
              f"{len(skipped)} not validatable, not run")
    else:
        print(f"[world-jobs-tick] VALIDATE: all {len(jobs)} registered job(s) parse OK")
    return 0


def do_status(as_json: bool) -> int:
    jobs, problems = load_jobs()
    rows = []
    for j in jobs:
        s = load_state(_state_file(j.name))
        rows.append({"job": j.name, "enabled": j.enabled, "interval_minutes": j.interval_minutes,
                     "agents": list(j.agents) if j.agents else None, "boxes": list(j.boxes) if j.boxes else None,
                     "platforms": list(j.platforms) if j.platforms else None,
                     "last_start": s.get("last_start"),
                     "last_end": s.get("last_end"), "last_verdict": s.get("last_verdict"),
                     "last_rc": s.get("last_rc"), "consecutive_failures": s.get("consecutive_failures", 0),
                     "running_since": s.get("running_since"), "runs": s.get("runs", 0)})
    if as_json:
        print(json.dumps({"jobs": rows, "problems": problems}, indent=2))
        return 0
    if not rows and not problems:
        print("world-jobs-tick: no jobs registered (world/config/tick-jobs.yaml and core/config/core-tick-jobs.yaml are absent or empty)")
    for r in rows:
        print(f"{r['job']}: {'on' if r['enabled'] else 'OFF'} every {r['interval_minutes']:g} min"
              f"{' for ' + ','.join(r['agents']) if r['agents'] else ''}"
              f"{' on ' + ','.join(r['boxes']) if r['boxes'] else ''}"
              f"{' on ' + ','.join(r['platforms']) if r['platforms'] else ''}; last start {r['last_start']}, "
              f"last end {r['last_end']}, verdict {r['last_verdict']} (rc {r['last_rc']}), "
              f"{r['consecutive_failures']} consecutive failure(s), {r['runs']} run(s)"
              f"{', RUNNING since ' + r['running_since'] if r['running_since'] else ''}")
    for p in problems:
        print(f"PROBLEM: {p}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tick", action="store_true", help="decide, claim, spawn each due job's run detached")
    ap.add_argument("--validate", action="store_true",
                    help="dry-parse the script args of every registered job whose script reads the sentinel WJT_VALIDATE=1 "
                         "(any other job is named and not run) before a registry edit lands; exit 0 when none is "
                         "refused, 1 with one line per refusal")
    ap.add_argument("--run", action="store_true", help="execute one job synchronously (spawned by --tick)")
    ap.add_argument("--job", help="with --run: the registered job to execute; with --tick: decide only this job")
    ap.add_argument("--show-output", action="store_true", help="with --run: print the job's own stdout/stderr (never logged)")
    ap.add_argument("--force", action="store_true", help="with --tick: skip the interval gate")
    ap.add_argument("--dry-run", action="store_true", help="with --tick: print the decisions; stamp and spawn nothing")
    ap.add_argument("--status", action="store_true", help="print this box's state per job")
    ap.add_argument("--json", action="store_true", help="with --status: JSON")
    ap.add_argument("--source", default="manual", help="caller tag recorded in the state and the log")
    args = ap.parse_args()
    try:
        if args.validate:
            return do_validate(args)
        if args.status:
            return do_status(args.json)
        if args.run:
            if not args.job:
                print("[world-jobs-tick] --run needs --job NAME", file=sys.stderr)
                return 0
            do_run(args.job, args.source, args.show_output)
            return 0
        if args.tick:
            return do_tick(args)
        ap.print_usage(sys.stderr)
        return 0
    except Exception as exc:                 # fail-open: never abort a loop's close or a worker's preamble
        print(f"[world-jobs-tick] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 0


if __name__ == "__main__":
    sys.exit(main())
