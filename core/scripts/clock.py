#!/usr/bin/env python3
"""clock.py - the core clock: each scheduled slot runs once across its candidate boxes ().

CARRIER. An OS timer installed by clock-install.sh runs clock-tick.sh every minute. No daemon and no session is
needed. The clock is for FLEET work that must happen at a set time whoever is working; box-local chores stay in the
framework ticks (guard-7851). A box that no registered job names gets no timer.
# Rationale (WHY an OS timer, a lease per slot and a done mark): core/config/rationale/core-clock.md

REGISTRY. core/config/clock-registry.yaml (the framework's; empty as shipped) and world/conventions/clock-jobs.yaml
(the world's, which wins on a shared name):

  jobs:
    - name: widget-sync               # kebab-case, unique
      script: widget_sync.py          # inside world/scripts/ (core/scripts/ for a framework job); .py or .sh
      args: [run, --quiet]            # argv after the script: strings only
      slot: {every_minutes: 10}       # or {daily_at: "06:30"} (quote it); times are UTC
      candidates:                     # in priority order, each with its standby delay
        - {box: box-a}
        - {box: box-b, delay_minutes: 20}
      catch_up_minutes: 10            # how late past slot + delay a box may still start it
      box_requires: ["command:git"]   # optional: file:<path>, command:<name>, module:<name>
      timeout_s: 600                  # the run is killed after this long (keep it under the period)
      alert_after_minutes: 30         # check judges a slot this long after the last candidate's delay
      first_slot: 2026-05-04T06:30    # optional, UTC: the first slot that counts. Give it to a new job, or check
                                      # reports the slot before it was registered as missed
      enabled: true

ONE FIRE PER SLOT. The lease is named clock/<job>/<slot> after the SCHEDULED time, never the wake time. With the
own-cloud backend it is a conditional-write object (s3_lease_store), so it holds across boxes. With the local backend
it is a file under core/logs/, which serves one box, so a job with more than one candidate is refused there. A finished run renews its lease far ahead (never a release: a
released lease reads as free), and a holder that died leaves an expired lease that a standby takes over. Only the
latest slot is ever considered: a box that was off never replays a backlog.

RECORDS. Every fire, refusal, skip and lease error is one line in core/logs/clock/fires.jsonl and in the shared
world/telemetry/clock-fires-<job>-YYYY-MM-DD.jsonl (the day of the slot).

CLI.  tick [--dry-run] | run --job J --slot S | check [--json] | jobs [--candidates-only] | validate | box
      tick, run and jobs take --box NAME (default: this box, cold_snapshot.box_name, which box prints).
check exits 0 when every job's judged slot ran ok (or is still running), 1 when one was missed or failed, and 2
when it cannot judge (a registry problem, an unreadable record, or a finished slot with no fire line).
"""
from __future__ import annotations

import argparse
import datetime as _dt
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import NamedTuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
PROJECT_ROOT = SCRIPT_DIR.parent.parent

from _dt import parse_naive_iso  # noqa: E402

try:
    from _paths import WORLD_DIR  # noqa: E402
except Exception:  # a box with no bound world: only the framework registry is read
    WORLD_DIR = None


def _load_tick():
    """world-jobs-tick.py, the script runner this clock shares: path rule, argv, timeout kill, verdicts, state files."""
    spec = importlib.util.spec_from_file_location("world_jobs_tick", SCRIPT_DIR / "world-jobs-tick.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


wjt = _load_tick()

EPOCH = _dt.datetime(1970, 1, 1)
JOB_KEYS = frozenset({"name", "script", "args", "slot", "candidates", "catch_up_minutes", "box_requires",
                      "timeout_s", "alert_after_minutes", "first_slot", "enabled"})
CATCH_UP_CAP_MIN = 720
TICK_SLACK_S = 120        # the timer fires once a minute: a slot this late is still on time
RUN_MARGIN_S = 300        # a run lease outlives the job's own timeout by this much
DONE_TTL_S = 7 * 86400    # a finished slot's lease: far past any catch-up window


class Job(NamedTuple):
    name: str
    script: Path
    args: tuple
    slot: tuple            # ("every", minutes) or ("daily", hour, minute)
    candidates: tuple      # ((box key, delay minutes), ...)
    catch_up_minutes: int
    box_requires: tuple
    timeout_s: int
    alert_after_minutes: int
    first_slot: _dt.datetime    # no slot before it is run or judged (EPOCH when the entry names none)
    enabled: bool


class Claim(NamedTuple):
    won: bool
    holder: str | None = None            # who holds (or ran) the slot when not won
    until: _dt.datetime | None = None    # the holder's lease expiry; None with a holder = the slot is spent
    handle: object = None                # what mark_done takes
    stolen_from: str | None = None


# ------------------------------------------------------------------------------------- time and slots ------
def utc_now() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None, microsecond=0)


def _iso(t: _dt.datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S")


def latest_slot(slot: tuple, at: _dt.datetime) -> _dt.datetime:
    """The newest scheduled time at or before at (naive UTC)."""
    if slot[0] == "every":
        period = slot[1] * 60
        return EPOCH + _dt.timedelta(seconds=int((at - EPOCH).total_seconds() // period) * period)
    today = at.replace(hour=slot[1], minute=slot[2], second=0, microsecond=0)
    return today if today <= at else today - _dt.timedelta(days=1)


def slot_id(t: _dt.datetime) -> str:
    return t.strftime("%Y%m%dT%H%MZ")


def period_minutes(slot: tuple) -> int:
    return slot[1] if slot[0] == "every" else 1440


def lease_name(job: Job, slot: _dt.datetime) -> str:
    return f"clock/{job.name}/{slot_id(slot)}"


# ---------------------------------------------------------------------------------------- the registry ------
def _int(value, lo: int, hi: int, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise ValueError(f"{what} must be a whole number {lo}..{hi}")
    return value


def _parse_slot(value) -> tuple:
    if isinstance(value, dict) and set(value) == {"every_minutes"}:
        return ("every", _int(value["every_minutes"], 1, 10080, "slot.every_minutes"))
    if isinstance(value, dict) and set(value) == {"daily_at"}:
        m = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", str(value["daily_at"]))
        if m:
            return ("daily", int(m.group(1)), int(m.group(2)))
    raise ValueError('slot must be {every_minutes: N} or {daily_at: "HH:MM"} (quote the time)')


def parse_job(ent, sdir: Path | None, where: str) -> Job:
    if not isinstance(ent, dict):
        raise ValueError("entry is not a mapping")
    unknown = set(ent) - JOB_KEYS
    if unknown:
        raise ValueError(f"unknown key(s) {sorted(map(str, unknown))}")
    name = ent.get("name")
    if not isinstance(name, str) or not wjt.NAME_RE.match(name):
        raise ValueError("name must be kebab-case, 1 to 63 characters")
    script, why = wjt._resolve_script(ent.get("script"), sdir, where)
    if script is None:
        raise ValueError(why)
    args = ent.get("args", [])
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise ValueError("args must be a list of strings")
    slot = _parse_slot(ent.get("slot"))
    cands = ent.get("candidates")
    if not isinstance(cands, list) or not cands:
        raise ValueError("candidates must be a non-empty list")
    parsed = []
    for c in cands:
        if (not isinstance(c, dict) or set(c) - {"box", "delay_minutes"} or not isinstance(c.get("box"), str)
                or not wjt._box_key(c["box"])):
            raise ValueError("each candidate is {box: NAME, delay_minutes: N}")
        parsed.append((wjt._box_key(c["box"]), _int(c.get("delay_minutes", 0), 0, 1440, "delay_minutes")))
    if len({b for b, _ in parsed}) != len(parsed):
        raise ValueError("a box is listed twice in candidates")
    requires = ent.get("box_requires", [])
    if not isinstance(requires, list) or not all(
            isinstance(r, str) and r.partition(":")[0] in ("file", "command", "module") and r.partition(":")[2]
            for r in requires):
        raise ValueError("box_requires entries are file:<path>, command:<name> or module:<name>")
    first = parse_naive_iso(ent["first_slot"]) if "first_slot" in ent else EPOCH
    if first is None:
        raise ValueError("first_slot must be a UTC time like 2026-05-04T06:30")
    enabled = ent.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be true or false")
    default_catch_up = min(period_minutes(slot), CATCH_UP_CAP_MIN)
    return Job(name, script, tuple(args), slot, tuple(parsed),
               _int(ent.get("catch_up_minutes", default_catch_up), 0, 10080, "catch_up_minutes"),
               tuple(requires),
               _int(ent.get("timeout_s", 600), 10, 3600, "timeout_s"),
               _int(ent.get("alert_after_minutes", 30), 1, 10080, "alert_after_minutes"),
               first, enabled)


def read_registry(path: Path | None, sdir: Path | None, where: str):
    """(jobs, problems). An absent or empty file is no jobs; anything unusable is a named problem, never "no jobs"."""
    if path is None or not path.exists():
        return [], []
    try:
        import yaml
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [], [f"{path.name}: unreadable ({type(exc).__name__})"]
    if data is None:
        return [], []
    if not isinstance(data, dict) or set(data) - {"jobs"} or not isinstance(data.get("jobs") or [], list):
        return [], [f"{path.name}: the file must be a mapping with the one key jobs, holding a list"]
    jobs, problems = [], []
    for i, ent in enumerate(data.get("jobs") or []):
        label = ent.get("name") if isinstance(ent, dict) else None
        try:
            job = parse_job(ent, sdir, where)
            if job.name in {j.name for j in jobs}:
                raise ValueError("duplicate name")
            jobs.append(job)
        except ValueError as exc:
            problems.append(f"{path.name}: job {label or i}: {exc}")
    return jobs, problems


def load_jobs(world_dir=WORLD_DIR, core_registry: Path | None = None):
    core_registry = core_registry or Path(os.environ.get("CLOCK_CORE_REGISTRY")
                                          or PROJECT_ROOT / "core" / "config" / "clock-registry.yaml")
    world, wp = read_registry(Path(world_dir) / "conventions" / "clock-jobs.yaml" if world_dir else None,
                              Path(world_dir) / "scripts" if world_dir else None, "world/scripts")
    core, cp = read_registry(core_registry, SCRIPT_DIR, "core/scripts")
    taken = {j.name for j in world}
    return world + [j for j in core if j.name not in taken], wp + cp


def unmet(requires) -> list:
    out = []
    for item in requires:
        kind, _, arg = item.partition(":")
        if kind == "file":
            ok = Path(arg.replace("{WORLD_PATH}", str(WORLD_DIR or ""))
                      .replace("{PROJECT_ROOT}", str(PROJECT_ROOT))).is_file()
        elif kind == "command":
            ok = shutil.which(arg) is not None
        else:
            try:
                ok = importlib.util.find_spec(arg) is not None
            except (ImportError, ValueError):
                ok = False
        if not ok:
            out.append(item)
    return out


# ---------------------------------------------------------------------------------------------- leases ------
class LocalLeases:
    """One box's slot leases as files (the local backend). A lock file serialises two ticks of this box."""

    def __init__(self, root: Path, one_box: bool = False):
        self.root = Path(root)
        self.one_box = one_box                  # these files are seen by this box only

    def _path(self, name: str) -> Path:
        return self.root / f"{name}.json"

    def read(self, name: str):
        try:
            return json.loads(self._path(name).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None

    def _write(self, name: str, doc: dict) -> None:
        path = self._path(name)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc), encoding="utf-8")
        os.replace(tmp, path)

    def claim(self, name: str, holder: str, ttl_s: int, now: _dt.datetime) -> Claim:
        path = self._path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = path.with_suffix(".lock")
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > 60:
                    lock.unlink()               # left by a killed process; the next tick takes the slot
            except FileNotFoundError:
                pass
            return Claim(False)
        try:
            doc = self.read(name)
            if doc is not None:
                until = parse_naive_iso(doc["expires_at"])
                if until > now:
                    return Claim(False, doc["holder"], until)
            self._write(name, {"holder": holder, "expires_at": _iso(now + _dt.timedelta(seconds=ttl_s))})
            return Claim(True, handle=name, stolen_from=doc["holder"] if doc else None)
        finally:
            lock.unlink()

    def mark_done(self, handle, ttl_s: int, now: _dt.datetime) -> None:
        doc = self.read(handle)
        doc["expires_at"] = _iso(now + _dt.timedelta(seconds=ttl_s))
        self._write(handle, doc)


class StoreLeases:
    """Slot leases as conditional-write objects (s3_lease_store): exactly one winner across boxes."""

    def __init__(self, store):
        self.store = store

    def read(self, name: str):
        return self.store.read(name)[0]

    def claim(self, name: str, holder: str, ttl_s: int, now: _dt.datetime) -> Claim:
        from s3_lease_store import LeaseFenceError, LeaseHeldError
        doc = self.read(name)
        try:
            if doc is None:
                return Claim(True, handle=self.store.acquire(name, holder, ttl_s, now=now))
            if doc.get("holder") is None:        # released by hand: the slot is spent, never run it again
                return Claim(False, doc.get("released_by") or "released")
            until = parse_naive_iso(doc["expires_at"])
            if until > now:
                return Claim(False, doc["holder"], until)
            return Claim(True, handle=self.store.steal(name, holder, ttl_s, now=now), stolen_from=doc["holder"])
        except LeaseHeldError as exc:
            return Claim(False, exc.holder, parse_naive_iso(exc.expires_at))
        except LeaseFenceError:
            return Claim(False)                  # another box moved it under us: look again next minute

    def mark_done(self, handle, ttl_s: int, now: _dt.datetime) -> None:
        self.store.renew(handle, ttl_s, now=now)


def state_dir() -> Path:
    env = os.environ.get("CLOCK_STATE_DIR")
    return Path(env) if env else SCRIPT_DIR.parent / "logs" / "clock"


def lease_store():
    """The slot leases of this box's storage backend."""
    from storage_backend import get_backend
    backend = get_backend()
    s3 = getattr(backend, "s3", None)
    if s3 is None:
        return LocalLeases(state_dir() / "leases", one_box=True)
    from s3_lease_store import S3LeaseStore
    prefix = f"{backend._customer_prefix()}{backend.env_id}"   # the own-cloud key prefix, as _s3_key builds it
    return StoreLeases(S3LeaseStore(s3=s3, bucket=backend.bucket, env_prefix=prefix))


# ----------------------------------------------------------------------------------------- the fire log ------
def fleet_log(job_name: str, slot: _dt.datetime) -> Path | None:
    """The shared fire log: one file per job per slot day, so each append rewrites a small file."""
    env = os.environ.get("CLOCK_FIRE_DIR")
    base = Path(env) if env else (Path(WORLD_DIR) / "telemetry" if WORLD_DIR else None)
    return base / f"clock-fires-{job_name}-{slot:%Y-%m-%d}.jsonl" if base else None


def _why(text: str) -> str:
    """A reason fit for the shared log: the home directory as ~, at most 300 characters."""
    return text.replace(str(Path.home()), "~")[:300]


def record(event: str, job: Job, slot: _dt.datetime, box: str, now: _dt.datetime, **extra) -> dict:
    rec = {"at": _iso(now), "event": event, "job": job.name, "slot": slot_id(slot), "box": box, **extra}
    wjt.append_record(state_dir() / "fires.jsonl", rec)
    path = fleet_log(job.name, slot)
    if path is not None:
        try:
            from _fileops import locked_append_jsonl
            path.parent.mkdir(parents=True, exist_ok=True)
            locked_append_jsonl(str(path), rec)
        except Exception as exc:
            print(f"[clock] WARN: fire log append failed: {type(exc).__name__}: {exc}", file=sys.stderr)
    return rec


def read_fires(job_name: str, slot: _dt.datetime) -> list:
    """The job's fire log of the slot's day, read through the storage backend. Raises when it cannot be read."""
    path = fleet_log(job_name, slot)
    if path is None:
        raise OSError("no world directory")
    from storage_backend import get_backend
    try:
        data = get_backend().read_authoritative_bytes(str(path))
    except FileNotFoundError:
        return []
    rows = []
    for line in data.decode("utf-8", "replace").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


# ------------------------------------------------------------------------------------ tick, run, check ------
def tick(jobs, box: str, now: _dt.datetime, spawn, dry: bool = False) -> list:
    """Decide, per job that names this box, whether to start its latest due slot. Returns [(job, slot id, what)]."""
    key = wjt._box_key(box)
    out = []
    for job in jobs:
        delays = dict(job.candidates)
        if not job.enabled or key not in delays:
            continue
        delay = _dt.timedelta(minutes=delays[key])
        slot = latest_slot(job.slot, now - delay)
        sid = slot_id(slot)
        if slot < job.first_slot:
            out.append((job.name, sid, "not-yet"))
            continue
        path = state_dir() / f"{job.name}.json"
        st = wjt.load_state(path)
        if st.get("slot") != sid:
            st = {"slot": sid}
        since = parse_naive_iso(st.get("running_since"))
        retry = parse_naive_iso(st.get("retry_after"))
        if st.get("done"):
            what = "done"
        elif since and (now - since).total_seconds() < job.timeout_s + RUN_MARGIN_S:
            what = "running"
        elif retry and now < retry:
            what = "waiting"
        elif now - (slot + delay) > _dt.timedelta(minutes=job.catch_up_minutes, seconds=TICK_SLACK_S):
            what = "too-late"
            if not dry:
                if not st.get("refused_logged"):     # another box holding the slot is not a skip
                    record("skip", job, slot, box, now, reason="past the catch-up window")
                st["done"] = True
                wjt.save_state(path, st)
        elif (missing := unmet(job.box_requires)):
            what = "requires"
            if not dry and not st.get("requires_logged"):
                record("skip", job, slot, box, now, reason="box_requires unmet", unmet=missing)
                st["requires_logged"] = True
                wjt.save_state(path, st)
        elif dry:
            what = "due"
        else:
            st["running_since"] = _iso(now)
            what = "started" if wjt.save_state(path, st) else "state-unwritable"
            if what == "started":
                spawn(job.name, sid, box)
        out.append((job.name, sid, what))
    return out


def _save_slot_state(path: Path, st: dict) -> None:
    """Save a run's state unless the tick has already moved this job on to a newer slot."""
    if str(wjt.load_state(path).get("slot") or "") <= st["slot"]:
        wjt.save_state(path, st)


def fire(job: Job, slot: _dt.datetime, box: str, leases, clock=utc_now):
    """Claim the slot, run the job once, mark the lease done. Returns the record written, or None."""
    sid = slot_id(slot)
    path = state_dir() / f"{job.name}.json"
    st = wjt.load_state(path)
    if st.get("slot") != sid:
        st = {"slot": sid}
    name = lease_name(job, slot)
    try:
        if getattr(leases, "one_box", False) and len(job.candidates) > 1:
            raise RuntimeError("more than one candidate box needs a cross-box lease store; this box's is local")
        claim = leases.claim(name, box, job.timeout_s + RUN_MARGIN_S, clock())
    except Exception as exc:
        st.pop("running_since", None)
        st["retry_after"] = _iso(clock() + _dt.timedelta(minutes=1))
        first = not st.get("error_logged")
        st["error_logged"] = True
        _save_slot_state(path, st)
        if not first:
            return None
        return record("error", job, slot, box, clock(), reason=_why(f"lease: {type(exc).__name__}: {exc}"))
    if not claim.won:
        st.pop("running_since", None)
        if claim.holder is not None and claim.until is None:
            st["done"] = True
        else:
            st["retry_after"] = _iso(claim.until or clock() + _dt.timedelta(minutes=1))
        first = claim.holder is not None and not st.get("refused_logged")
        if first:
            st["refused_logged"] = True
        _save_slot_state(path, st)
        if not first:
            return None
        return record("refused", job, slot, box, clock(), holder=claim.holder,
                      until=_iso(claim.until) if claim.until else None)
    started = time.monotonic()
    res = wjt.execute(wjt.command_for(job), job.timeout_s)
    verdict = wjt.verdict_of(res)
    if verdict != "ok":              # this box's run log only: a job's output never goes to the shared log
        print(f"[clock] {job.name} {sid}: {verdict} rc={res.rc}\n{(res.err or res.out)[-2000:]}", file=sys.stderr)
    note = None
    try:
        leases.mark_done(claim.handle, max(DONE_TTL_S, 2 * 60 * period_minutes(job.slot)), clock())
    except Exception as exc:
        note = f"done mark failed: {type(exc).__name__}"
        print(f"[clock] WARN: {name}: {note}: {exc}", file=sys.stderr)
    st.pop("running_since", None)
    st.pop("retry_after", None)
    st["done"] = True
    _save_slot_state(path, st)
    extra = {"verdict": verdict, "rc": res.rc, "duration_s": round(time.monotonic() - started, 1),
             "delay_minutes": dict(job.candidates).get(wjt._box_key(box), 0)}
    if claim.stolen_from:
        extra["stolen_from"] = claim.stolen_from
    if note:
        extra["note"] = note
    return record("fire", job, slot, box, clock(), **extra)


def check(jobs, leases, now: _dt.datetime, fires=read_fires) -> list:
    """Judge each enabled job's latest slot that every candidate has had time to run. Raises if unreadable."""
    rows = []
    for job in jobs:
        if not job.enabled:
            continue
        late = max(d for _, d in job.candidates) + job.alert_after_minutes
        slot = latest_slot(job.slot, now - _dt.timedelta(minutes=late))
        if slot < job.first_slot:
            continue
        sid = slot_id(slot)
        ran = [r for r in fires(job.name, slot) if r.get("slot") == sid and r.get("event") == "fire"]
        if ran:
            verdict = "OK" if ran[-1].get("verdict") == "ok" else "FAILED"
            detail = f"ran on {ran[-1].get('box')}: {ran[-1].get('verdict')}"
        else:
            doc = leases.read(lease_name(job, slot))
            until = parse_naive_iso(doc.get("expires_at")) if doc else None
            if doc and doc.get("holder") and until and until > now:
                if (until - now).total_seconds() > job.timeout_s + RUN_MARGIN_S:
                    verdict, detail = "UNLOGGED", f"the lease is marked done by {doc['holder']}; no fire line"
                else:
                    verdict, detail = "RUNNING", f"held by {doc['holder']} until {doc['expires_at']}"
            else:
                verdict, detail = "MISSED", "no candidate recorded a fire"
        rows.append({"job": job.name, "slot": sid, "verdict": verdict, "detail": detail})
    return rows


def _spawn(job_name: str, sid: str, box: str) -> None:
    """Start the run detached: a tick returns at once, whatever the job takes."""
    state_dir().mkdir(parents=True, exist_ok=True)
    with open(state_dir() / "run-errors.log", "ab") as errors:
        kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": errors,
                        "cwd": str(PROJECT_ROOT)}
        if os.name == "nt":
            kwargs["creationflags"] = 0x08000000 | 0x00000200      # NO_WINDOW | NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen([sys.executable, str(SCRIPT_DIR / "clock.py"), "run", "--job", job_name, "--slot", sid,
                          "--box", box], **kwargs)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tick")
    t.add_argument("--dry-run", action="store_true")
    r = sub.add_parser("run")
    r.add_argument("--job", required=True)
    r.add_argument("--slot", required=True)
    c = sub.add_parser("check")
    c.add_argument("--json", action="store_true")
    j = sub.add_parser("jobs")
    j.add_argument("--candidates-only", action="store_true")
    sub.add_parser("validate")
    sub.add_parser("box")
    for p in (t, r, j):
        p.add_argument("--box")
    args = ap.parse_args(argv)
    if args.cmd == "box":
        print(wjt._this_box())
        return 0
    jobs, problems = load_jobs()
    for p in problems:
        print(f"[clock] {p}", file=sys.stderr)
    if args.cmd == "validate":
        print(f"clock: {len(jobs)} job(s), {len(problems)} problem(s)")
        return 1 if problems else 0
    if args.cmd == "check":
        try:
            rows = check(jobs, lease_store(), utc_now())
        except Exception as exc:
            print(f"UNREADABLE: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 2
        for row in rows:
            print(json.dumps(row) if args.json else f"{row['verdict']} {row['job']} {row['slot']}: {row['detail']}")
        if any(row["verdict"] in ("MISSED", "FAILED") for row in rows):
            return 1
        return 2 if problems or any(row["verdict"] == "UNLOGGED" for row in rows) else 0
    box = args.box or wjt._this_box()
    if args.cmd == "jobs":
        for job in jobs:
            if not args.candidates_only or (job.enabled and wjt._box_key(box) in dict(job.candidates)):
                print(job.name)
        return 0
    if not wjt._box_key(box):
        print("[clock] this box cannot be named; nothing runs", file=sys.stderr)
        return 1
    if args.cmd == "tick":
        for name, sid, what in tick(jobs, box, utc_now(), _spawn, dry=args.dry_run):
            if what in ("started", "due", "too-late", "requires", "state-unwritable"):
                print(f"[clock] {name} {sid}: {what}")
        return 0
    job = next((x for x in jobs if x.name == args.job), None)
    if job is None:
        print(f"[clock] {args.job}: no usable registry entry", file=sys.stderr)
        return 1
    slot = _dt.datetime.strptime(args.slot, "%Y%m%dT%H%MZ")
    try:
        leases = lease_store()
    except Exception as exc:
        record("error", job, slot, box, utc_now(), reason=_why(f"no lease store: {type(exc).__name__}: {exc}"))
        return 1
    rec = fire(job, slot, box, leases)
    if rec:
        print(json.dumps(rec))
    return 0


if __name__ == "__main__":
    sys.exit(main())
