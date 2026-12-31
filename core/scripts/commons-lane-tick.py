#!/usr/bin/env python3
"""commons-lane-tick.py: the trigger of the commons contribution lane (, unit U4a).

WHAT IT IS. One call per loop iteration (iteration-close.sh, productivity-check) that decides
whether a sweep is due and, when it is, spawns it detached: `commons-lane.sh queue`, then
`commons-lane.sh send`. It adds no rule about WHAT may leave. The queue and send stages keep every
gate they have (the dial, the world's commons-lane.yaml, the local screen, the gateway's tier, the
daily cap); this file decides WHEN, and records what happened.

INERT UNTIL ARMED. The first condition that fails ends the tick, and `last_decision` in the state
file says which:
  1. the world has a commons-lane.yaml (no world has one until its operator writes it);
  2. that file's `tick.agent` names THIS agent. One sender per world: with N agents on N boxes
     sharing one world, N loops would each send the same lessons inside the sync window;
  3. this process is not a worker Body (a worker's stores are a cache, and it does not run the
     loop's close);
  4. the dial permits egress (COMMONS_POLICY selective or public);
  5. `tick.every_minutes` of WALL CLOCK have passed since the last spawn (0 = every iteration) and
     no earlier run is still going. A cadence keyed on iterations closed is re-armed by the empty
     iteration that closes without doing the work (rb-10594).

REPORT FIRST (guard-314). With `tick.send: false`, the default, a run queues for real (local ledger
rows only) and runs `send --dry-run`: no credential is used, nothing is called, nothing is written.
The tick log shows what WOULD leave. The operator reads it, then flips `send: true`. Nothing in
this file sends: the only network code of the lane is commons_send.py, behind its own gates.

FAIL-OPEN. Any error here is one stderr line and exit 0: the loop never waits on the commons.

FILES. State: <agent>/session/commons-lane-tick-state.json (last spawn, last decision, last result).
Log: core/logs/commons-lane-tick-<agent>.jsonl, one counts-only record per run (never a lesson's
text). core/logs/ is gitignored and outside every governed root.

CLI
  --tick          decide, stamp, spawn the run detached (what iteration-close.sh calls)
  --run           execute the sweep synchronously (spawned by --tick)
  --force         with --tick: skip the interval gate (every other gate stays)
  --dry-run       with --tick: print the decision; stamp and spawn nothing
  --source TAG    caller tag recorded in the state and the log

The WHY (a tick and not a hook, one sender, report first): core/config/rationale/commons-lane-tick.md.
Config keys and CLI: core/config/conventions/commons-contribution.md.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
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
    from _paths import AGENT_DIR, AGENT_NAME, WORLD_DIR
except Exception:                                    # satellite / test boxes
    AGENT_DIR = AGENT_NAME = WORLD_DIR = None

from _dt import parse_naive_iso  # shared tolerant naive-ISO parse

CONFIG_NAME = "commons-lane.yaml"        # commons_lane.CONFIG_NAME; checked by a stat before that module loads
STATE_NAME = "commons-lane-tick-state.json"
WRAPPER = SCRIPT_DIR / "commons-lane.sh"
QUEUE_TIMEOUT = int(os.environ.get("CL_TICK_QUEUE_TIMEOUT") or 900)
SEND_TIMEOUT = int(os.environ.get("CL_TICK_SEND_TIMEOUT") or 900)
# A run that began longer ago than both stages' timeouts plus a margin is dead, whatever the state says.
RUN_STALE_SECONDS = QUEUE_TIMEOUT + SEND_TIMEOUT + 300
# Decisions that leave nothing on disk: they are the fleet-wide default and say "this world has not
# opted in", so a world that never opts in never gets a state file from this tick.
UNPERSISTED = ("no_world", "no_config", "unbound")
FAILING = ("queue_failed", "queue_refused", "queue_timeout", "send_failed", "send_refused", "send_timeout", "unreadable")


class Result(NamedTuple):
    rc: int | None          # None: the process never ran or was killed on the timeout
    out: str
    err: str
    timed_out: bool


# ------------------------------------------------------------------------------ state ------
def _now() -> _dt.datetime:
    return _dt.datetime.now()


def _iso(when: _dt.datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%S")


def state_path() -> Path | None:
    env = os.environ.get("CL_TICK_STATE_PATH")
    if env:
        return Path(env)
    return Path(AGENT_DIR) / "session" / STATE_NAME if AGENT_DIR else None


def log_path(agent: str) -> Path:
    env = os.environ.get("CL_TICK_LOG_PATH")
    if env:
        return Path(env)
    return SCRIPT_DIR.parent / "logs" / f"commons-lane-tick-{agent or 'unbound'}.jsonl"


def load_state(path: Path | None) -> dict:
    try:
        if path and path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
    except Exception:
        pass
    return {}


def save_state(path: Path | None, state: dict) -> bool:
    """Atomic tmp+replace, the housekeeping-tick idiom. True when the state reached the disk: a caller
    about to act on the strength of a stamp must check, because a stamp that was not saved is no claim."""
    if not path:
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(path)
        return True
    except Exception as exc:
        print(f"[commons-lane-tick] state save failed: {exc}", file=sys.stderr)
        return False


def append_record(path: Path, record: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n")
    except Exception as exc:
        print(f"[commons-lane-tick] log append failed: {exc}", file=sys.stderr)


def _last_record(path: Path) -> dict | None:
    """The newest parseable record of the tick log, or None. Reads only the tail of the file."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 8192))
            lines = fh.read().splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        return record if isinstance(record, dict) else None
    return None


def log_unsaved_claim(agent: str, source: str, now: _dt.datetime) -> None:
    """The one durable sign that the tick cannot stamp its claim. The state file is what a run is
    held off by, so when it cannot be written there is nowhere to remember that this was already
    said; the log's own last line is that memory, which keeps a stuck disk to one record per
    stretch rather than one per iteration."""
    path = log_path(agent)
    last = _last_record(path)
    if last is not None and last.get("verdict") == "claim_unsaved":
        return
    append_record(path, {"ts": _iso(now), "op": "commons-lane-tick", "agent": agent, "source": source,
                         "verdict": "claim_unsaved"})


def is_due(state: dict, every_minutes: int, now: _dt.datetime) -> bool:
    last = parse_naive_iso(state.get("last_run"))
    if last is None:
        return True                       # no stamp, or an unreadable one: run rather than wedge forever
    return (now - last).total_seconds() >= every_minutes * 60


def is_running(state: dict, now: _dt.datetime) -> bool:
    since = parse_naive_iso(state.get("running_since"))
    return since is not None and (now - since).total_seconds() < RUN_STALE_SECONDS


# ---------------------------------------------------------------------------- the decision --
def decide(*, world_dir, agent: str, role: str, state: dict, now: _dt.datetime, force: bool = False) -> dict:
    """{"due": bool, "reason": str, "detail": str | None, "tick": dict | None}. Cheapest gate
    first; the world's config is read only after a stat says it exists."""
    def no(reason, detail=None, tick=None):
        return {"due": False, "reason": reason, "detail": detail, "tick": tick}

    if not world_dir:
        return no("no_world")
    if not (Path(world_dir) / CONFIG_NAME).is_file():
        return no("no_config")
    if not agent:
        return no("unbound")
    import commons_lane as lane          # deferred: importing it compiles the local screen
    try:
        tick = lane.load_config(world_dir)["tick"]
    except lane.ConfigError as exc:
        return no("config_error", str(exc))
    if not tick["agent"]:
        return no("tick_not_armed", "tick.agent is not set in " + CONFIG_NAME, tick)
    if tick["agent"] != agent.lower():
        return no("other_agent", f"the sender is {tick['agent']}", tick)
    if role == "worker":
        return no("worker_body", None, tick)
    verdict, detail = lane.egress_verdict()
    if verdict != "allow":
        return no("dial_" + verdict, detail, tick)
    if is_running(state, now):
        return no("already_running", state.get("running_since"), tick)
    if not force and not is_due(state, tick["every_minutes"], now):
        return no("not_due", None, tick)
    return {"due": True, "reason": "due", "detail": None, "tick": tick}


def do_tick(args) -> int:
    sp = state_path()
    if sp is None:                       # no bound agent directory: the lane needs a bound agent anyway
        return 0
    agent = os.environ.get("MIND_AGENT") or AGENT_NAME or ""
    state = load_state(sp)
    now = _now()
    d = decide(world_dir=WORLD_DIR, agent=agent, role=os.environ.get("BODY_ROLE") or "", state=state, now=now,
               force=args.force)
    if args.dry_run:
        print(json.dumps({"op": "commons-lane-tick", "due": d["due"], "reason": d["reason"], "detail": d["detail"]}))
        return 0
    if not d["due"]:
        if d["reason"] not in UNPERSISTED and state.get("last_decision") != d["reason"]:
            state.update(last_decision=d["reason"], last_decision_at=_iso(now))
            save_state(sp, state)
        if d["reason"] == "config_error" and state.get("last_config_error") != d["detail"]:
            state["last_config_error"] = d["detail"]
            save_state(sp, state)
            print(f"[commons-lane-tick] WARN: {d['detail']}; the tick does nothing until it is fixed", file=sys.stderr)
        return 0
    # Claim FIRST (stamp), then spawn: a crash after the stamp waits one interval, and a run that
    # never reports leaves `running_since`, which goes stale on its own (RUN_STALE_SECONDS).
    state.update(last_run=_iso(now), running_since=_iso(now), last_source=args.source, last_decision="due",
                 last_decision_at=_iso(now))
    state.pop("last_config_error", None)
    if not save_state(sp, state):
        # A stamp that did not land holds nothing off, so spawning anyway would start a run on EVERY tick.
        print("[commons-lane-tick] WARN: the claim stamp could not be saved, so no run is started this tick", file=sys.stderr)
        log_unsaved_claim(agent, args.source, now)
        return 0
    kwargs: dict = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "stdin": subprocess.DEVNULL,
                    "cwd": str(PROJECT_ROOT)}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000 | 0x00000200      # NO_WINDOW | NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen([sys.executable, str(SCRIPT_DIR / "commons-lane-tick.py"), "--run", "--source", args.source],
                         **kwargs)
    except Exception as exc:
        state.pop("running_since", None)
        state.update(last_decision="spawn_failed", last_decision_at=_iso(now))
        save_state(sp, state)
        print(f"[commons-lane-tick] could not spawn the run: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 0
    print(json.dumps({"op": "commons-lane-tick", "spawned": True, "send": bool(d["tick"]["send"])}))
    return 0


# ----------------------------------------------------------------------------------- the run --
def run_wrapper(args: list, timeout: int, wrapper: Path | None = None) -> Result:
    """One commons-lane.sh call. Never raises: a call that could not run is a Result with rc None."""
    from _runtime_bash import bash_cmd          # guard-580: never a bare "bash" argv
    try:
        proc = subprocess.run(bash_cmd(wrapper or WRAPPER, *args), capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, cwd=str(PROJECT_ROOT), stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return Result(None, "", "", True)
    except Exception as exc:
        return Result(None, "", type(exc).__name__, False)
    return Result(proc.returncode, proc.stdout or "", proc.stderr or "", False)


def _json_of(result: Result):
    try:
        data = json.loads(result.out)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _said(result: Result, data: dict | None) -> str:
    """The first line of what a call that did not simply succeed said, cut short; the lane prints
    reasons, not lessons. stderr first: a stage that printed its summary AND failed (one store
    unreadable) keeps its reason there. stdout counts only when it is not a summary already parsed."""
    if result.rc == 0 and data is not None:
        return ""
    text = (result.err or "").strip() or ("" if data is not None else (result.out or "").strip())
    return (text.splitlines() or [""])[0][:200]


def _pick(data: dict | None, keys: tuple) -> dict:
    return {k: data[k] for k in keys if data and k in data}


def summarize_queue(result: Result) -> dict:
    data = _json_of(result)
    out = {"rc": result.rc, **_pick(data, ("evaluated", "unchanged", "inactive", "screened", "duplicate", "before_cutoff",
                                            "baseline_set", "contributed_now_unshareable", "not_shared", "refused"))}
    if isinstance(out.get("refused"), dict):
        out["refused_total"] = sum(v for v in out["refused"].values() if isinstance(v, int))
    if data is None and result.rc == 0 and "OFF" in result.out:
        out["off"] = True
    elif _said(result, data):
        out["said"] = _said(result, data)
    return out


def summarize_send(result: Result) -> dict:
    data = _json_of(result)
    out = {"rc": result.rc, **_pick(data, ("outcome", "mode", "tier", "selected", "previewed", "accepted", "contributed",
                                            "gateway_contributed", "rejected", "conflicts", "unlisted", "duplicate",
                                            "skipped", "cap", "sent_before", "sent_today", "unreadable_stores"))}
    if _said(result, data):
        out["said"] = _said(result, data)
    return out


def verdict_of(queue: Result, send: Result | None) -> str:
    if queue.timed_out:
        return "queue_timeout"
    if queue.rc is None:
        return "unreadable"
    if queue.rc == 2:
        return "queue_refused"
    if queue.rc != 0:
        return "queue_failed"
    if _json_of(queue) is None and "OFF" in queue.out:
        return "off"
    if send is None:
        return "unreadable"
    if send.timed_out:
        return "send_timeout"
    if send.rc is None:
        return "unreadable"
    if send.rc == 2:
        return "send_refused"
    if send.rc != 0:
        return "send_failed"
    return "ok"


def do_run(source: str) -> dict:
    t0 = time.time()
    sp = state_path()
    state = load_state(sp)
    agent = os.environ.get("MIND_AGENT") or AGENT_NAME or ""
    record = {"ts": _iso(_now()), "op": "commons-lane-tick", "agent": agent, "source": source}
    try:
        import commons_lane as lane
        tick = lane.load_config(WORLD_DIR)["tick"]
        record["mode"] = "send" if tick["send"] else "report"
        queue = run_wrapper(["queue", "--json"], QUEUE_TIMEOUT)
        record["queue"] = summarize_queue(queue)
        send = None
        if queue.rc == 0 and not record["queue"].get("off"):
            # THE report-first line (guard-314): without `send: true` the stage only reports.
            send = run_wrapper(["send", "--json"] + ([] if tick["send"] else ["--dry-run"]), SEND_TIMEOUT)
            record["send"] = summarize_send(send)
        record["verdict"] = verdict_of(queue, send)
    except Exception as exc:                 # fail-open: the record says it, the loop never sees it
        record["verdict"] = "unreadable"
        record["error"] = type(exc).__name__
    record["duration_s"] = round(time.time() - t0, 1)
    append_record(log_path(agent), record)
    state = load_state(sp)                   # re-read: --tick may have written while this ran
    state.pop("running_since", None)
    state["last_result"] = {"at": record["ts"], "verdict": record["verdict"], "mode": record.get("mode"),
                            "duration_s": record["duration_s"]}
    state["consecutive_failures"] = state.get("consecutive_failures", 0) + 1 if record["verdict"] in FAILING else 0
    save_state(sp, state)
    if record["verdict"] in FAILING:
        print(f"[commons-lane-tick] WARN: verdict={record['verdict']}; this world's commons sweep did not complete "
              f"(see {log_path(agent).name})", file=sys.stderr)
    return record


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tick", action="store_true", help="decide, stamp, spawn the run detached")
    ap.add_argument("--run", action="store_true", help="execute the sweep synchronously (spawned by --tick)")
    ap.add_argument("--force", action="store_true", help="with --tick: skip the interval gate")
    ap.add_argument("--dry-run", action="store_true", help="with --tick: print the decision; stamp and spawn nothing")
    ap.add_argument("--source", default="manual", help="caller tag recorded in the state and the log")
    args = ap.parse_args()
    try:
        if args.run:
            do_run(args.source)
            return 0
        if args.tick:
            return do_tick(args)
        ap.print_usage(sys.stderr)
        return 0
    except Exception as exc:                 # fail-open: never abort the loop's close
        print(f"[commons-lane-tick] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 0


if __name__ == "__main__":
    sys.exit(main())
