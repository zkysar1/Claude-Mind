"""start-join-worker: /start's cross-box join-as-worker steps, CW-pre..CW2, as ONE call ().

Why one call. A Body restarted with /clear and /start <agent> used to run each worker step as
its own model step, and its turn could end between any two of them: before binding.yaml (the
stop hook then ALLOWs every turn end as gate=no-agent) or before body-manifest.yaml (gate=
no-runner). The session is then never held and stops after every turn. Measured 2026-11-04/05
on a worker fleet: 4 of 5 relaunches needed an operator note, and the stop point varied; the
same steps chained into ONE Bash call ran first time (one Body, 13:40Z 11-05).

The steps, in the order /start's worker branch states them:
  CW0    the reducer is LIVE on ANOTHER machine (runner-claim.sh status rc 0, holder not this
         box), and this box's agent-mode is autonomous (worker-loop's minimum_mode). Checked
         before anything is written: run on the reducer's own box, CW-pre would delete the
         live runner's files, and the stop hook routes on them (rb-9643).
  CW-pre delete the three reducer-shaped files from agents/<agent>/session/.
  CW0.5  session-binding-write.sh, then sid-collision-check.sh (rc 0 only).
  CW0.6  init-mind.sh: a worker never runs /boot (g-115-13654). On a box whose world and
         meta .initialized markers are BOTH present the call gets INIT_BACKFILL=0: the
         seed-backfill walk (init-world.sh) is the reducer /start's job, and on a large
         world cache the walk outruns the whole-join budget and halts the join at rc 124
         (g-115-16389). The rc 124 HALT text names INIT_BACKFILL=0 as the remedy.
  CW1a   owncloud-pull.sh --only working-memory.yaml. rc 0 with local_ahead>0 counts as 3; on
         3, wm-mirror-adopt.sh (rc 0 only, g-375-226).
  CW1b   body-manifest.sh write --role worker --reducer-sid remote.
  CW2    session telemetry, fire-and-forget.
The caller then runs Skill(worker-loop), which is CW3.

Exit: 0 joined · 2 usage · 3 HALT before any write (nothing changed) · 4 HALT after a write.
The last stdout line is RESULT=JOINED or RESULT=HALT step=<step> reason=<reason>. Every step
runs inside ONE budget, _BUDGET_S, under the caller's 600 s Bash timeout: a step still running
at the budget is stopped with its whole process group and the join HALTs with a RESULT line,
rather than being killed by the caller between the binding and the manifest. Every step is
safe to repeat, so the remedy for any rc 4 HALT is to re-run the same call.
"""
from __future__ import annotations

import argparse
import os
import re
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from _runtime_bash import bash_cmd

SCRIPTS = Path(__file__).resolve().parent
REDUCER_FILES = ("running-session-id", "latest-session-id", "runner-token")
_HOLDER = re.compile(r"RUNNING on '([^']+)'")
_AGE = re.compile(r"heartbeat (\d+)s old")
_LOCAL_AHEAD = re.compile(r" local_ahead=(\d+) ")
_BUDGET_S = 570  # the whole join, inside the caller's 600000 ms Bash timeout


@dataclass(frozen=True)
class Ran:
    rc: int
    out: str


class Halt(Exception):
    def __init__(self, step: str, reason: str) -> None:
        super().__init__(f"{step}: {reason}")
        self.step = step
        self.reason = reason


class Gateway:
    """The side effects, each one a sibling script or a file operation on this box."""

    def __init__(self, agent: str, sid: str, root: Path, budget_s: float = _BUDGET_S) -> None:
        self.agent = agent
        self.sid = sid
        self.root = root
        self.budget_s = budget_s
        self.deadline = time.monotonic() + budget_s

    def run(self, script: str, *args: str, env_extra: dict[str, str] | None = None) -> Ran:
        """One sibling script, inside what is left of the budget. On timeout the step's WHOLE
        process group is killed: subprocess.run kills only the bash, and a grandchild holding
        the pipe would block the read past the caller's timeout (precheck-deferrable-battery
        _run_script, the same shape). env_extra overrides the caller's environment for THIS
        step only (CW0.6's INIT_BACKFILL=0, g-115-16389)."""
        left = self.deadline - time.monotonic()
        if left < 1:
            return Ran(124, f"{script} not started: the join's {self.budget_s:.0f}s budget is spent; re-run the same call")
        env = dict(os.environ, MIND_AGENT=self.agent, MIND_SID=self.sid, **(env_extra or {}))
        kw = {"start_new_session": True} if os.name != "nt" else {}
        try:
            p = subprocess.Popen(
                bash_cmd(SCRIPTS / script, *args), cwd=self.root, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", **kw,
            )
        except OSError as exc:
            return Ran(127, f"{script} did not start: {exc}")
        try:
            out, _ = p.communicate(timeout=left)
            return Ran(p.returncode, out or "")
        except subprocess.TimeoutExpired:
            try:
                if os.name != "nt":
                    os.killpg(p.pid, signal.SIGKILL)
                else:
                    p.kill()
            except OSError:
                pass
            try:
                out, _ = p.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                out = ""
            return Ran(124, f"{out or ''}\n{script} stopped at the join's {self.budget_s:.0f}s budget; re-run the same call")

    def machine_ids(self) -> set[str]:
        ids = {socket.gethostname(), socket.gethostname().split(".")[0]}
        mid = os.environ.get("MACHINE_ID", "").strip()
        if mid and mid.lower() != "unknown":
            ids.add(mid)
        return ids

    def remove_reducer_files(self) -> list[str]:
        from _paths import agent_state_dir

        state = agent_state_dir(self.agent)
        removed = []
        for name in REDUCER_FILES:
            path = state / name
            if path.is_file():
                path.unlink()
                removed.append(name)
        return removed

    def telemetry(self) -> None:
        try:
            from _session_telemetry import write_open

            write_open(sid=self.sid, agent=self.agent, mode="worker", started_by="claude-code")
        except Exception:  # noqa: BLE001 -- telemetry must never abort a join (CW2)
            pass


def cw1a_rc(ran: Ran) -> int:
    """The pull's rc as /start CW1a reads it: an exit 0 that skipped a diverged copy is 3."""
    m = _LOCAL_AHEAD.search(ran.out)
    if ran.rc == 0 and m and int(m.group(1)) > 0:
        return 3
    return ran.rc


def backfill_skippable() -> bool:
    """True when the world and meta .initialized markers BOTH exist on this box: the
    seed-backfill pass is the reducer /start's job, and a worker join that runs it can
    outrun the whole-join budget on a large world cache (init-world.sh's PRE_FILE_COUNT
    find walk, g-115-16389). Marker resolution follows init-world.sh/init-meta.sh:
    MIND_WORLD > WORLD_PATH (world), MIND_META > META_PATH (meta). Any unresolved or
    unreadable path counts as NOT skippable, so a fresh box still seeds."""
    try:
        world = os.environ.get("MIND_WORLD") or os.environ.get("WORLD_PATH") or ""
        meta = os.environ.get("MIND_META") or os.environ.get("META_PATH") or ""
        if not world or not meta:
            return False
        return (Path(world) / ".initialized").is_file() and (Path(meta) / ".initialized").is_file()
    except OSError:
        return False


def run(agent: str, sid: str, gw: Gateway, say: Callable[[str], None] = print) -> int:
    wrote = False
    try:
        if not sid:
            raise Halt("CW0.5", "empty session id ($MIND_SID)")
        status = gw.run("runner-claim.sh", "status", "--agent", agent)
        holder = _HOLDER.search(status.out)
        if status.rc != 0 or holder is None:
            raise Halt("CW0", f"no live reducer for {agent} (runner-claim status rc {status.rc})")
        if holder.group(1) in gw.machine_ids():
            raise Halt("CW0", f"the live reducer for {agent} is THIS box ({holder.group(1)})")
        mode = gw.run("session-mode-get.sh")
        if mode.rc != 0 or mode.out.strip() != "autonomous":
            raise Halt("CW0", f"agent-mode is {mode.out.strip()!r}, not 'autonomous': run /start")
        age = _AGE.search(status.out)
        say(
            f"JOINING: the reducer for {agent} is alive on {holder.group(1)}"
            f"{f' (heartbeat {age.group(1)}s old)' if age else ''}; this box joins as a SECOND"
            " BODY. This worker executes goals; the reducer keeps encode/reflect/consolidate."
        )

        wrote = True
        removed = gw.remove_reducer_files()
        say(f"CW-pre removed={','.join(removed) or 'none'}")

        bind = gw.run(
            "session-binding-write.sh", "--sid", sid, "--agent", agent,
            "--mode", "autonomous", "--retire-legacy",
        )
        say(f"CW0.5 binding rc={bind.rc}")
        if bind.rc != 0:
            raise Halt("CW0.5", f"session-binding-write rc {bind.rc}: {bind.out.strip()[-300:]}")
        col = gw.run("sid-collision-check.sh", agent, sid)
        say(f"CW0.5 SIDCOL_RC={col.rc}")
        if col.rc != 0:
            raise Halt("CW0.5", f"sid-collision-check rc {col.rc}: {col.out.strip()[-300:]}")

        init_env = {"INIT_BACKFILL": "0"} if backfill_skippable() else None
        if init_env:
            say("CW0.6 INIT_BACKFILL=0 (world+meta .initialized present; backfill is the reducer's)")
        init = gw.run("init-mind.sh", agent, env_extra=init_env)
        say(f"CW0.6 CW06_RC={init.rc}")
        if init.rc != 0:
            extra = ""
            if init.rc == 124:
                extra = ("; the seed-backfill walk is the suspect (init-world.sh's find over the "
                         "world cache) — a worker join never needs it: re-run with "
                         "INIT_BACKFILL=0 bash core/scripts/start-join-worker.sh "
                         f"--agent {agent}")
            raise Halt("CW0.6", f"init-mind rc {init.rc}: {init.out.strip()[-300:]}{extra}")

        pull = gw.run("owncloud-pull.sh", "--agent", agent, "--only", "working-memory.yaml")
        fresh = cw1a_rc(pull)
        say(f"CW1a CW1A_FRESH_RC={fresh}")
        if fresh == 3:
            adopt = gw.run("wm-mirror-adopt.sh", "--agent", agent)
            result = next((l for l in adopt.out.splitlines() if l.startswith("RESULT=")), "")
            say(f"CW1a-adopt rc={adopt.rc} {result}".rstrip())
            if adopt.rc != 0:
                raise Halt("CW1a", f"wm-mirror-adopt rc {adopt.rc} {result}".rstrip())
        elif fresh != 0:
            raise Halt("CW1a", f"owncloud-pull rc {fresh}: {pull.out.strip()[-300:]}")

        manifest = gw.run(
            "body-manifest.sh", "write", "--sid", sid, "--agent", agent,
            "--role", "worker", "--reducer-sid", "remote",
        )
        say(f"CW1b manifest rc={manifest.rc}")
        if manifest.rc != 0:
            raise Halt("CW1b", f"body-manifest write rc {manifest.rc}: {manifest.out.strip()[-300:]}")

        gw.telemetry()
        say("RESULT=JOINED next=Skill(worker-loop)")
        return 0
    except Halt as h:
        say(f"RESULT=HALT step={h.step} reason={h.reason}")
        return 4 if wrote else 3


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--agent", default=os.environ.get("MIND_AGENT", ""))
    ap.add_argument("--sid", default=os.environ.get("MIND_SID", ""))
    args = ap.parse_args(argv)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", args.agent or ""):
        print(f"usage: start-join-worker.sh --agent <name> (got {args.agent!r})", file=sys.stderr)
        return 2
    sys.path.insert(0, str(SCRIPTS))
    from _paths import PROJECT_ROOT

    def say(line: str) -> None:
        print(line, flush=True)

    return run(args.agent, args.sid.strip(), Gateway(args.agent, args.sid.strip(), Path(PROJECT_ROOT)), say)


if __name__ == "__main__":
    sys.exit(main())
