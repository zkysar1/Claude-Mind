#!/usr/bin/env python3
"""The loop digest's tail probes (Phase 8-stop, the Phase 8.8 cadence pair, Phase 10) in one call.

Every non-recurring close used to make four read-only calls in a row after
Phase 8 and read one exit code from each. This runs the same scripts in the
same order, all at Phase 8-stop, and prints one line per probe:

  STOP   session-signal-exists.sh stop-requested.
         rc 0  -> "STOP: requested", then the JSON line and exit 10. Nothing else
                  runs, so the tree scan below (two tree-read.sh reads, --debt
                  included) never joins the stop path.
         rc 1  -> "STOP: no" (also a missing agent: the script exits 1 then, which
                  the digest always read as no stop).
         other -> "STOP: unknown (...)". Not a stop, so the rest still runs.
  TREE   tree-maintain-cadence.sh (rc 0 fire, 1 not due, 2 an input unreadable).
         "TREE: fire <args> (reasons: ...; tight_zone_skip=...)", "TREE: not-due",
         or "TREE: error <error>". rc 2, any other rc, or output that is not its
         JSON line is an error line, never not-due.
  EVOLVE evolution-cadence-check.sh, the gate precheck 0.5j also runs (shared
         last_evolution_at_time stamp). rc 0 -> "EVOLVE: fire", anything else ->
         "EVOLVE: noop" (its rc 1 is both "not due" and "error" by design, fail-open),
         each with the script's own stdout; its stderr is passed through unchanged.
  CTX    context-budget-banner.sh, run only when TREE or EVOLVE fires, so the
         tight-zone skip has its banner line without another call. The banner is
         printed verbatim; a failed banner prints "BANNER: error ...", which is no
         banner (no banner, no skip).
  STATE  session-state-get.sh: "STATE: <what it printed>" (NO_AGENT included). A state
         that could not be read prints "STATE: ? (...)" and says to read it again:
         it is not a stopped agent, so the loop must not BREAK on it.

Each line is printed as soon as it is known: a call the harness cuts off during the
tree scan still shows its STOP line.

Each line but the banner ends with the script it came from in [brackets], so a
caller whose line went stale (a skill ran since) re-runs that one script. One
part's failure never stops another part or reads as clean: each part that ran has
its own line. Then one JSON line. Exit 10 when a stop is requested, else 0.

Why the tree floor compares unowned_actionable, not total:
core/config/rationale/tree-debt-floor-unowned.md.

Takes no arguments. Read-only: it writes nothing; the skills it points at
(/tree maintain, /aspirations-evolve) stay the caller's to run.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

STOP_EXIT = 10
TIMEOUTS = {"tree-maintain-cadence.sh": 300}  # two tree-read.sh reads, 120 s each


def _run(script: str, *args: str) -> subprocess.CompletedProcess:
    from _runtime_bash import bash_cmd  # guard-580/581: never a bare "bash"
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          timeout=TIMEOUTS.get(script, 120))


def _call(run, script, *args):
    """(rc, stdout, stderr); a runner that raises becomes rc None with the error."""
    try:
        p = run(script, *args)
        return p.returncode, p.stdout or "", p.stderr or ""
    except Exception as exc:  # noqa: BLE001 - reported on the part's own line
        return None, "", "%s could not run: %s" % (script, str(exc)[:200])


def _tail(text, n=200):
    return " ".join(text.split())[-n:]


def _stop(run, say, rec):
    rc, _out, err = _call(run, "session-signal-exists.sh", "stop-requested")
    if rc == 0:
        rec["stop"] = "requested"
    elif rc == 1:
        rec["stop"] = "no"
    else:
        rec["stop"] = "unknown"
        rec["stop_error"] = "rc=%s: %s" % (rc, _tail(err))
    say.append("STOP: %s" % rec["stop"]
               + (" (%s)" % rec["stop_error"] if "stop_error" in rec else "")
               + " [session-signal-exists.sh]")
    return rec["stop"] == "requested"


def _tree(run, say, rec):
    rc, out, err = _call(run, "tree-maintain-cadence.sh")
    data = None
    lines = out.strip().splitlines()
    if lines:
        try:
            data = json.loads(lines[-1])
        except json.JSONDecodeError:
            data = None
    if not isinstance(data, dict):
        data = {}
    if rc == 0 and data.get("fire") is True:
        verdict = "fire"
    elif rc == 1 and data.get("fire") is False:
        verdict = "not-due"
    else:
        verdict = "error"
        if "error" not in data:
            data["error"] = "rc=%s: %s" % (rc, _tail(err or out) or "no JSON line")
    rec["tree"] = dict(data, rc=rc, verdict=verdict)
    if verdict == "fire":
        say.append("TREE: fire %s(reasons: %s; tight_zone_skip=%s) [tree-maintain-cadence.sh]" % (
            (data.get("args") or "") + (" " if data.get("args") else ""),
            ",".join(data.get("reasons") or []),
            str(data.get("tight_zone_skip")).lower()))
    elif verdict == "not-due":
        say.append("TREE: not-due [tree-maintain-cadence.sh]")
    else:
        say.append("TREE: error %s [tree-maintain-cadence.sh]" % _tail(str(data["error"])))
    return verdict == "fire"


def _evolve(run, say, rec, err_out):
    rc, out, err = _call(run, "evolution-cadence-check.sh")
    verdict = "fire" if rc == 0 else "noop"
    msg = _tail(out, 400)
    if rc not in (0, 1):
        msg = ("rc=%s " % rc + msg).strip()
    rec["evolve"] = {"rc": rc, "verdict": verdict, "out": out.strip(), "err": err.strip()}
    say.append("EVOLVE: %s%s [evolution-cadence-check.sh]" % (verdict, " " + msg if msg else ""))
    if err.strip():
        err_out.append(err.rstrip("\n"))
    return verdict == "fire"


def _banner(run, say, rec):
    rc, out, err = _call(run, "context-budget-banner.sh")
    line = out.strip()
    if rc == 0 and line:
        rec["banner"] = line
        say.append(line)
    else:
        rec["banner"] = None
        rec["banner_error"] = "rc=%s: %s" % (rc, _tail(err or out) or "no output")
        say.append("BANNER: error %s [context-budget-banner.sh]" % rec["banner_error"])


def _state(run, say, rec):
    rc, out, err = _call(run, "session-state-get.sh")
    state = out.strip() or "?"
    rec["state"] = state
    note = ""
    if rc != 0 or state == "?":
        rec["state_error"] = "rc=%s: %s" % (rc, _tail(err) or "no output")
        note = " (%s; not a state, read it again before any BREAK)" % rec["state_error"]
    say.append("STATE: %s%s [session-state-get.sh]" % (state, note))


class _Say(list):
    """Prints each line when it is known, so a scan the caller cuts off cannot take
    the lines before it along."""

    def append(self, line):
        super().append(line)
        print(line, flush=True)


def tail(run=None, say=None):
    """(record, stdout lines, stderr lines). Runner injectable for tests."""
    run = run or _run
    say = [] if say is None else say
    err_out: list[str] = []
    rec: dict = {}
    if _stop(run, say, rec):
        return rec, say, err_out
    fired = _tree(run, say, rec)
    fired = _evolve(run, say, rec, err_out) or fired
    if fired:
        _banner(run, say, rec)
    _state(run, say, rec)
    return rec, say, err_out


def main(argv=None, run=None) -> int:
    if argv:
        print("loop-tail: takes no arguments", file=sys.stderr)
        return 2
    rec, _, err_out = tail(run, _Say())
    for line in err_out:
        print(line, file=sys.stderr)
    print(json.dumps(rec))
    return STOP_EXIT if rec.get("stop") == "requested" else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
