#!/usr/bin/env python3
"""felt-sense-checkin Phase 8 in one call: stamp the tick, make drained/, print two paths.

    felt-sense-record.sh

Three steps, in the order the skill typed them by hand until LLM-reduction
item 439:
  1. stamp   fresh-eyes-record-tick.sh last_felt_sense_checkin. That script
             stays the ONLY writer of the slot: this one never writes it.
             LOAD-BEARING: the cadence gate (felt-sense-cadence-check.py) reads
             the slot to decide whether to fire again.
  2. mkdir   agents/<agent>/temp/drained/. The 7-lane summary goes straight
             there, archival by design (g-115-1838).
  3. print   the report path and the journal_file value, from ONE clock read:
               report: agents/<agent>/temp/drained/felt-sense-YYYY-MM-DDTHH-MM-SS.md
               journal_file: {agent}/journal/YYYY/MM/YYYY-MM-DD.md
             The clock is local time, which the repo's TZ=UTC posture makes
             naive UTC: the same clock `date +%Y-%m-%dT%H-%M-%S` read when the
             skill built these by hand. journal_file is agent-relative, with no
             `agents/` prefix (the shape journal.md and the daemon store).

A failed step never skips a later one: before this script the report and the
journal entry were written after a failed stamp, and they still are. The
first line says whether the stamp landed, and the last line gives the exit
code and why, so a failed stamp never reads as success.

Exit 0 every step landed · 1 the stamp failed (the tick's own rc is on the
stamp line) · 3 the stamp landed and drained/ could not be created · 2 no
agent bound (MIND_AGENT unset): the tick still ran, no path is printed; or
an argument was given, refused before the stamp so an exploratory `--help`
never writes the slot (the tick's own g-115-4556 lesson).

The incident history behind each step:
core/config/rationale/felt-sense-record-tick.md
"""

from __future__ import annotations

import subprocess
import sys
from datetime import datetime
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

# The cadence gate's own slot name (felt-sense-cadence-check.py SLOT_NAME).
SLOT = "last_felt_sense_checkin"
TIMEOUT_S = 300


def default_run(argv: list) -> tuple:
    """(rc, stdout, stderr); rc None when the call could not run."""
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=TIMEOUT_S)
        return r.returncode, r.stdout, r.stderr
    except (OSError, subprocess.SubprocessError) as exc:
        return None, "", str(exc)


def _last_line(*texts: str) -> str:
    for text in texts:
        lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
        if lines:
            return lines[-1]
    return "no output"


def paths(agent_name: str, agent_dir: Path, now: datetime) -> tuple:
    """(drained dir, report path, journal_file value) for one clock reading."""
    drained = agent_dir / "temp" / "drained"
    report = drained / f"felt-sense-{now.strftime('%Y-%m-%dT%H-%M-%S')}.md"
    journal_file = f"{agent_name}/journal/{now.strftime('%Y/%m/%Y-%m-%d')}.md"
    return drained, report, journal_file


def _shown(path: Path) -> str:
    try:
        path = path.resolve().relative_to(Path.cwd().resolve())
    except (OSError, ValueError):
        pass
    return path.as_posix()


def record(agent_name: str, agent_dir: Path | None, now: datetime,
           run=default_run, bash_cmd=None) -> tuple:
    """Run the three steps; return (exit code, output lines)."""
    if bash_cmd is None:
        from _runtime_bash import bash_cmd  # guard-580
    lines = []

    rc, out, err = run(bash_cmd(SCRIPTS / "fresh-eyes-record-tick.sh", SLOT))
    stamped = rc == 0
    lines.append("stamp: ok" if stamped else
                 f"stamp: FAILED (rc={rc}: {_last_line(err, out)}) - {SLOT} was not "
                 "written; the cadence gate fires again until a stamp lands")

    if not agent_name or agent_dir is None:
        lines.append("report: unavailable (no agent bound: MIND_AGENT unset)")
        lines.append("journal_file: unavailable (no agent bound: MIND_AGENT unset)")
        code = 1 if not stamped else 2
        lines.append(f"felt-sense-record: exit {code} (no agent bound"
                     + ("; the stamp failed)" if not stamped else ")"))
        return code, lines

    drained, report, journal_file = paths(agent_name, agent_dir, now)
    made = True
    try:
        drained.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        made = False
        lines.append(f"drained: FAILED ({exc.strerror or exc.__class__.__name__}: "
                     f"{_shown(drained)}) - the report Write will fail too")
    lines.append(f"report: {_shown(report)}")
    lines.append(f"journal_file: {journal_file}")

    if not stamped:
        code, why = 1, "the stamp did NOT land; write the report and journal entry anyway"
    elif not made:
        code, why = 3, "the stamp landed; drained/ could not be created"
    else:
        code, why = 0, "the stamp landed"
    lines.append(f"felt-sense-record: exit {code} ({why})")
    return code, lines


def main(argv=None, run=default_run, now=None, bash_cmd=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv:
        print(f"felt-sense-record: takes no arguments (got {argv[0]!r})", file=sys.stderr)
        print("usage: felt-sense-record.sh", file=sys.stderr)
        return 2
    import _paths
    code, lines = record(_paths.AGENT_NAME, _paths.AGENT_DIR,
                         now or datetime.now(), run, bash_cmd)
    for line in lines:
        print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())
