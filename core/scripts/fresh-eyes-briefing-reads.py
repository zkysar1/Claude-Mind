#!/usr/bin/env python3
"""The five fixed reads of /fresh-eyes-review Phase 2.4-2.6b, in one call
(eleven, from Phase 2.2, with --from 2.2; /fresh-eyes-program's three with
--program).

Phase 2.4-2.6b had the model make five reads, one per turn, in a fixed order
with no branch between them, resolving <META_DIR> by hand for the second. This
script makes the same reads through the same wrappers with the same arguments,
in the same order, and prints each one's output verbatim:

  2.4   bash core/scripts/curriculum-evaluate.sh
  2.4   tail -n 5 <META_DIR>/evolution-log.jsonl  (read here; META_DIR from _paths)
  2.5   wm-read.sh portfolio_health_signal
  2.6   team-state-read.sh --json | bash core/scripts/partner-snapshot.sh --detail
  2.6b  partner-beliefs.sh

--from 2.2 first makes the fixed reads of Phase 2.2-2.3b, the same way:

  2.2   program-portfolio.sh --json, then --source agent --json (one block each)
  2.2b  team-state-read.sh --field strategic_focus --json
  2.2b  bash core/scripts/directive-mix-check.sh
  2.3   pq-signal-classify.sh --agent $MIND_AGENT
  2.3b  board-read.sh --channel findings --since 30d --unread-only --json
          | board-signal-classify.py --agent $MIND_AGENT --with-text

With MIND_AGENT unset the two --agent reads are not run (a FAILED block),
never run with an empty name. In this mode every FAILED block also prints
"<step> <read>: not read (<rc>); fallback: `<command>`", the command the skill
step names, and all the reads share CALL_BUDGET seconds (each still at most
READ_TIMEOUT), so eleven slow reads cannot outlast the Bash tool's 600 s cap:
a read the budget cannot cover is "not run", a FAILED block like any other.

Every reading of the output stays with the model: the dev_stage_signal
disposition, each belief read to full length and classified, the 2.6c write.

A read that fails is never turned into an empty value: its block header says
FAILED with its rc (an exit code, "timeout after Ns" or "not run: <why>"), and
its stdout and stderr follow whole. The other reads still run. A missing,
unreadable or unresolved evolution log is a failed read (`missing: <path>`,
`unreadable: <error>`, `unresolved: META_DIR`), never "no recent entries". For
the 2.6 pipe both exit codes are shown; the block fails when either is
non-zero (team-state-read.sh's stdout still goes to partner-snapshot.sh, as
the pipe did).

Nothing is cut. A block over INLINE_MAX bytes, or one that would take the
printed total past TOTAL_INLINE_MAX, is written whole to a new
fresh-eyes-reads-* folder in the session scratch home,
<agent dir>/temp/scratch/$MIND_SID/, and its header names the file to Read:
one combined stdout over the Bash tool's 30,000-character cut would be cut by
the tool, where five separate calls were not. With no MIND_AGENT / MIND_SID
or an unwritable folder, the block is printed inline whole with a NOTE naming
its size and the command to re-run on its own.

Each read has its own READ_TIMEOUT (just under the tool's 120 s default that
each read had as its own call); on timeout the read's whole process group is
killed, so a grandchild holding the pipe cannot hang the call.

--conventions (only beside --from 2.2) also does the skill's Step 0 check in
process: loop-entry-gates.py's conventions_lines on this skill's `conventions:`
front matter, through context_reads.run_check with peek=True, so it writes
nothing. Right after line 1 it prints "conventions: Read <path>" per path not
in context, "conventions: all in context", or "conventions: not checked
(<why>)" when the check raised or failed; then Step 0 runs load-conventions.sh
by hand. It is not a read: the count, the blocks and the exit code are the same.

--program makes, instead, the three fixed reads of /fresh-eyes-program
Phase 2.3, 2.4 and 2.6b, in order, with the same budget and `not read` lines:

  2.3   team-state-read.sh --json | bash core/scripts/partner-snapshot.sh
          --detail --completions 20
  2.4   program-portfolio.sh --json
  2.6b  bash core/scripts/fresh-eyes-program-prepass.sh --drift-posts

The drift read, last, is not held to READ_TIMEOUT: it gets what is left of the
budget, since its two board reads can take minutes on a box with many unread posts.
--drift-posts exits 0 on its own "drift-posts: not read", which then reaches
the model in its block as `board_signals: unknown`, never a number.

Usage: fresh-eyes-briefing-reads.py [--from 2.2 [--conventions] | --program]
Exit 0 when every read succeeded, 1 when any failed (all still ran), 2 on usage.
"""
import datetime as dt
import importlib.util
import os
import signal
import subprocess
import sys
import time
from collections import deque
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
SKILL_MD = SCRIPT_DIR.parents[1] / ".claude" / "skills" / "fresh-eyes-review" / "SKILL.md"

READ_TIMEOUT = 115
LOG_LINES = 5
INLINE_MAX = 8000
TOTAL_INLINE_MAX = 24000
CALL_BUDGET = 570
AGENT_ARG = '--agent "$MIND_AGENT"'
BOARD_CMD = ("board-read.sh --channel findings --since 30d --unread-only --json"
             f" | py -3 core/scripts/board-signal-classify.py {AGENT_ARG} --with-text")
NO_AGENT = "not run: MIND_AGENT unset (the read would pass an empty --agent)"


def run(script, *args, input=None, timeout=READ_TIMEOUT):
    """Run one wrapper. Return (rc, stdout, stderr); rc is an int, or a string
    when the read did not finish ("timeout after Ns", "not run: <why>")."""
    from _runtime_bash import bash_cmd
    kw = {"start_new_session": True} if os.name != "nt" else {}
    path = SCRIPT_DIR / script
    try:
        p = subprocess.Popen(
            [sys.executable, str(path), *args] if path.suffix == ".py" else bash_cmd(path, *args),
            stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            errors="replace", **kw)
    except Exception as exc:
        return f"not run: {exc}", "", ""
    try:
        out, err = p.communicate(input=input, timeout=timeout)
        return p.returncode, out, err
    except subprocess.TimeoutExpired:
        try:
            if os.name != "nt":
                os.killpg(p.pid, signal.SIGKILL)
            else:
                p.kill()
        except Exception:
            pass
        try:
            out, err = p.communicate(timeout=5)
        except Exception:
            out = err = ""
        return f"timeout after {timeout}s", out or "", err or ""


def meta_dir():
    try:
        from _paths import META_DIR
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"
    return (Path(META_DIR), "") if META_DIR else (None, "no MIND_META / META_PATH configured")


def log_tail(meta, why, n=LOG_LINES):
    """The last n lines of <meta>/evolution-log.jsonl, as tail -n prints them."""
    if meta is None:
        return 1, "", f"unresolved: META_DIR ({why})"
    path = meta / "evolution-log.jsonl"
    if not path.is_file():
        return 1, "", f"missing: {path}"
    total, last = 0, deque(maxlen=n)
    try:
        with open(path, "rb") as fh:
            for line in fh:
                total += 1
                last.append(line)
    except OSError as exc:
        return 1, "", f"unreadable: {exc}"
    head = f"path: {path} ({len(last)} of {total} lines)\n"
    return 0, head + b"".join(last).decode("utf-8", "replace"), ""


def budgeted(runner, clock=time.monotonic, budget=CALL_BUDGET):
    """runner, with every read's timeout cut to what is left of budget."""
    end = clock() + budget

    def call(script, *args, input=None, timeout=READ_TIMEOUT):
        left = int(end - clock())
        if left < 1:
            return f"not run: the call's {budget}s budget is spent", "", ""
        return runner(script, *args, input=input, timeout=min(timeout, left))
    return call


def conventions():
    """Step 0's check for this skill, read-only: loop-entry-gates.py's conventions_lines."""
    try:
        spec = importlib.util.spec_from_file_location("loop_entry_gates", SCRIPT_DIR / "loop-entry-gates.py")
        leg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(leg)
        return list(leg.conventions_lines(skill_md=SKILL_MD,
                                          session_id=os.environ.get("MIND_SID") or None))
    except Exception as exc:  # noqa: BLE001 - Step 0 falls back to load-conventions.sh
        return [f"conventions: not checked ({type(exc).__name__}: {str(exc)[:120]})"]


def reads(runner=run, meta=None, early=False, program=False):
    """The five reads in order (eleven with early, three with program). Each is
    {step, name, cmd, rc, ok, out, err}; rc is the text the header shows ("rc 0",
    "rc timeout after 115s", ...)."""
    blocks = []

    def add(step, name, cmd, rc, out, err, ok=None):
        blocks.append({"step": step, "name": name, "cmd": cmd, "out": out, "err": err,
                       "rc": rc if ok is not None else f"rc {rc}",
                       "ok": rc == 0 if ok is None else ok})

    def pipe(step, name, cmd, first, second):
        a_rc, a_out, a_err = runner(*first)
        b_rc, b_out, b_err = runner(*second, input=a_out)
        err = (f"[{first[0]} stderr]\n{a_err}" if a_err else "") + b_err
        add(step, name, cmd, f"{first[0]} rc {a_rc}, {second[0]} rc {b_rc}", b_out, err,
            ok=a_rc == 0 and b_rc == 0)

    if program:
        pipe("2.3", "partner-snapshot.sh",
             "team-state-read.sh --json | bash core/scripts/partner-snapshot.sh --detail --completions 20",
             ("team-state-read.sh", "--json"), ("partner-snapshot.sh", "--detail", "--completions", "20"))
        add("2.4", "program-portfolio.sh", "program-portfolio.sh --json",
            *runner("program-portfolio.sh", "--json"))
        # The drift read is last and gets what is left of the budget: it sends two board reads, and on a
        # box with many unread posts it has measured 224 s, past READ_TIMEOUT (PR 819 review).
        add("2.6b", "fresh-eyes-program-prepass.sh",
            "bash core/scripts/fresh-eyes-program-prepass.sh --drift-posts",
            *runner("fresh-eyes-program-prepass.sh", "--drift-posts", timeout=CALL_BUDGET))
        return blocks

    if early:
        agent = os.environ.get("MIND_AGENT", "")
        add("2.2", "program-portfolio.sh", "program-portfolio.sh --json",
            *runner("program-portfolio.sh", "--json"))
        add("2.2", "program-portfolio.sh --source agent", "program-portfolio.sh --source agent --json",
            *runner("program-portfolio.sh", "--source", "agent", "--json"))
        add("2.2b", "team-state-read.sh", "team-state-read.sh --field strategic_focus --json",
            *runner("team-state-read.sh", "--field", "strategic_focus", "--json"))
        add("2.2b", "directive-mix-check.sh", "bash core/scripts/directive-mix-check.sh",
            *runner("directive-mix-check.sh"))
        pq = f"pq-signal-classify.sh {AGENT_ARG}"
        if agent:
            add("2.3", "pq-signal-classify.sh", pq, *runner("pq-signal-classify.sh", "--agent", agent))
            pipe("2.3b", "board-signal-classify.py", BOARD_CMD,
                 ("board-read.sh", "--channel", "findings", "--since", "30d", "--unread-only", "--json"),
                 ("board-signal-classify.py", "--agent", agent, "--with-text"))
        else:
            add("2.3", "pq-signal-classify.sh", pq, NO_AGENT, "", "", ok=False)
            add("2.3b", "board-signal-classify.py", BOARD_CMD, NO_AGENT, "", "", ok=False)

    add("2.4", "curriculum-evaluate.sh", "bash core/scripts/curriculum-evaluate.sh",
        *runner("curriculum-evaluate.sh"))
    m, why = meta if meta is not None else meta_dir()
    add("2.4", "evolution-log.jsonl", f"tail -n {LOG_LINES} <META_DIR>/evolution-log.jsonl",
        *log_tail(m, why))
    add("2.5", "wm-read.sh", "wm-read.sh portfolio_health_signal",
        *runner("wm-read.sh", "portfolio_health_signal"))
    pipe("2.6", "partner-snapshot.sh", "team-state-read.sh --json | bash core/scripts/partner-snapshot.sh --detail",
         ("team-state-read.sh", "--json"), ("partner-snapshot.sh", "--detail"))
    add("2.6b", "partner-beliefs.sh", "partner-beliefs.sh", *runner("partner-beliefs.sh"))
    return blocks


def _body(b):
    text = b["out"]
    if b["err"]:
        text += ("" if not text or text.endswith("\n") else "\n") + "--- stderr ---\n" + b["err"]
    return text


def _scratch():
    agent, sid = os.environ.get("MIND_AGENT", ""), os.environ.get("MIND_SID", "")
    if not agent or not sid:
        return None, "MIND_AGENT or MIND_SID unset"
    try:
        from _paths import agent_dir
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S")
        d = agent_dir(agent) / "temp" / "scratch" / sid / f"fresh-eyes-reads-{stamp}-{os.getpid()}"
        d.mkdir(parents=True, exist_ok=False)
        return d, ""
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"


def render(blocks, scratch=_scratch, notread=False, pre=()):
    failed = [f"{b['step']} {b['name']} ({b['rc']})" for b in blocks if not b["ok"]]
    lines = [f"fresh-eyes-briefing-reads: {len(blocks)} reads, {len(failed)} failed"
             + (": " + "; ".join(failed) if failed else "")] + list(pre)
    folder, why, shown = None, "", 0
    for i, b in enumerate(blocks, 1):
        head = f"=== {b['step']} {b['cmd']} ({b['rc']}{'' if b['ok'] else ' FAILED'}"
        miss = ([f"{b['step']} {b['name']}: not read ({b['rc']}); fallback: `{b['cmd']}`"]
                if notread and not b["ok"] else [])
        body = _body(b)
        size = len(body.encode("utf-8"))
        if size > INLINE_MAX or shown + size > TOTAL_INLINE_MAX:
            if folder is None and not why:
                folder, why = scratch()
            note = why
            if folder is not None:
                f = folder / f"read-{i}.txt"
                try:
                    f.write_text(body, encoding="utf-8")
                    lines.append(f"{head}; {size} bytes, written whole to {f}: Read it) ===")
                    lines += miss
                    continue
                except OSError as exc:
                    note = f"{type(exc).__name__}: {exc}"
            lines.append(head + ") ===")
            lines += miss
            lines.append(f"NOTE: {size} bytes printed inline (no scratch file: {note});"
                         f" if the output was cut, run `{b['cmd']}` on its own")
        else:
            lines.append(head + ") ===")
            lines += miss
        shown += size
        lines.append(body.rstrip("\n"))
    return "\n".join(lines) + "\n"


def main(argv=None, runner=run, meta=None, scratch=_scratch, clock=time.monotonic,
         check=conventions):
    argv = sys.argv[1:] if argv is None else argv
    early = argv in (["--from", "2.2"], ["--from", "2.2", "--conventions"],
                     ["--conventions", "--from", "2.2"])
    conv = early and "--conventions" in argv
    program = argv == ["--program"]
    if argv and not early and not program:
        print("usage: fresh-eyes-briefing-reads.sh [--from 2.2] [--conventions, only with --from 2.2]"
              f" | --program (got {' '.join(argv)})", file=sys.stderr)
        return 2
    pre = check() if conv else []
    budget = early or program
    blocks = reads(budgeted(runner, clock) if budget else runner, meta, early, program)
    sys.stdout.write(render(blocks, scratch, notread=budget, pre=pre))
    return 0 if all(b["ok"] for b in blocks) else 1


if __name__ == "__main__":
    sys.exit(main())
