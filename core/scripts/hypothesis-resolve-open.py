#!/usr/bin/env python3
"""The three fixed calls of /review-hypotheses resolve Step 1, in one call.

resolve.md Step 1 had the model make three calls, one per turn, in a fixed
order with constant arguments (only --hypothesis varies, and only for the
third). This script makes the same calls, in the same order, with the same
arguments, and prints each one's output whole under its own exit code:

  1.0   py -3 core/scripts/hypothesis-discovered-overdue-sweep.py --apply --output json
        (run here with this interpreter, the python3 the .sh wrapper resolved)
  1.0b  bash core/scripts/hypothesis-landed-channel-sweep.sh --output json
  due   bash core/scripts/hypothesis-due-list.sh [--hypothesis <id>]

The order is load-bearing: the sweep's promotions land before the due list
reads. No later call depends on an earlier one's success, so a call that fails
does not stop the next one, as the model ran them: a failed sweep promotes
nothing and the due list still reads what is there.

It adds no logic of its own: no parsing of what a call found, no filtering.
Every reading stays with the model: each needs_judgment and
eligible_needs_judgment record, every flagged hypothesis, every resolution.

A call that does not answer is never shown as an empty result. Its header says
`<call>: not run/unknown (<reason>)`, where the reason is its exit code, a
timeout, "not run: <why>", or output that cannot be read (a sweep whose stdout
is not one JSON object, a due list that printed nothing). Its stdout and stderr
follow whole. The other calls still run.

Nothing is cut. A block over INLINE_MAX bytes, or one that would take the
printed total past TOTAL_INLINE_MAX, is written whole to a new
hypothesis-resolve-open-* folder in the session scratch home,
<agent dir>/temp/scratch/$MIND_SID/, and its header names the file to Read.
With no MIND_AGENT / MIND_SID or an unwritable folder, the block is printed
inline whole with a NOTE naming its size and the call to run on its own.

Each call has its own CALL_TIMEOUT (just under the tool's 120 s default that
each had as its own call); on timeout its whole process group is killed.

Usage: hypothesis-resolve-open.py [--hypothesis <id>]
Exit 0 when all three answered, 1 when any did not (all still ran), 2 on usage.
"""
import datetime as dt
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

CALL_TIMEOUT = 115
INLINE_MAX = 8000
TOTAL_INLINE_MAX = 24000
SWEEP = "hypothesis-discovered-overdue-sweep.py"
LANDED = "hypothesis-landed-channel-sweep.sh"
DUE = "hypothesis-due-list.sh"


def run(script, *args, timeout=CALL_TIMEOUT):
    """Run one call: a .py with this interpreter, a .sh through bash. Return
    (rc, stdout, stderr); rc is an int, or a string when the call did not
    finish ("timeout after Ns", "not run: <why>")."""
    from _runtime_bash import bash_cmd
    path = SCRIPT_DIR / script
    argv = [sys.executable, str(path), *args] if script.endswith(".py") else bash_cmd(path, *args)
    kw = {"start_new_session": True} if os.name != "nt" else {}
    try:
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, errors="replace", **kw)
    except Exception as exc:
        return f"not run: {exc}", "", ""
    try:
        out, err = p.communicate(timeout=timeout)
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


def _json_object(out):
    try:
        return isinstance(json.loads(out), dict)
    except ValueError:
        return False


def calls(hypothesis=None, runner=run):
    """The three calls in order. Each is {step, cmd, rc, ok, out, err}; rc is
    the text the header shows ("rc 0", "rc 2", "timeout after 115s", ...)."""
    due_args = ("--hypothesis", hypothesis) if hypothesis else ()
    plan = [
        ("1.0", f"py -3 core/scripts/{SWEEP} --apply --output json", SWEEP,
         ("--apply", "--output", "json"), _json_object, "stdout is not one JSON object"),
        ("1.0b", f"bash core/scripts/{LANDED} --output json", LANDED,
         ("--output", "json"), _json_object, "stdout is not one JSON object"),
        ("due", " ".join(("bash core/scripts/" + DUE,) + due_args), DUE,
         due_args, lambda out: bool(out.strip()), "printed nothing"),
    ]
    blocks = []
    for step, cmd, script, args, readable, unreadable in plan:
        rc, out, err = runner(script, *args)
        if not isinstance(rc, int):
            text, ok = rc, False
        elif rc != 0:
            text, ok = f"rc {rc}", False
        elif not readable(out):
            text, ok = f"rc 0, {unreadable}", False
        else:
            text, ok = "rc 0", True
        blocks.append({"step": step, "cmd": cmd, "rc": text, "ok": ok, "out": out, "err": err})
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
        d = agent_dir(agent) / "temp" / "scratch" / sid / f"hypothesis-resolve-open-{stamp}-{os.getpid()}"
        d.mkdir(parents=True, exist_ok=False)
        return d, ""
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"


def render(blocks, scratch=_scratch):
    bad = [f"{b['step']} ({b['rc']})" for b in blocks if not b["ok"]]
    lines = [f"hypothesis-resolve-open: {len(blocks)} calls, {len(bad)} not run/unknown"
             + (": " + "; ".join(bad) if bad else "")]
    folder, why, shown = None, "", 0
    for i, b in enumerate(blocks, 1):
        head = f"=== {b['step']} {b['cmd']}" + (f" ({b['rc']}" if b["ok"] else f": not run/unknown ({b['rc']}")
        body = _body(b)
        size = len(body.encode("utf-8"))
        if size > INLINE_MAX or shown + size > TOTAL_INLINE_MAX:
            if folder is None and not why:
                folder, why = scratch()
            note = why
            if folder is not None:
                f = folder / f"call-{i}.txt"
                try:
                    f.write_text(body, encoding="utf-8")
                    lines.append(f"{head}; {size} bytes, written whole to {f}: Read it) ===")
                    continue
                except OSError as exc:
                    note = f"{type(exc).__name__}: {exc}"
            lines.append(head + ") ===")
            lines.append(f"NOTE: {size} bytes printed inline (no scratch file: {note});"
                         f" if the output was cut, run `{b['cmd']}` on its own")
        else:
            lines.append(head + ") ===")
        shown += size
        lines.append(body.rstrip("\n"))
    return "\n".join(lines) + "\n"


def main(argv=None, runner=run, scratch=_scratch):
    argv = sys.argv[1:] if argv is None else argv
    if argv and not (len(argv) == 2 and argv[0] == "--hypothesis" and argv[1]
                     and not argv[1].startswith("-")):
        print("usage: hypothesis-resolve-open.sh [--hypothesis <id>] (got: "
              + " ".join(argv) + ")", file=sys.stderr)
        return 2
    blocks = calls(argv[1] if argv else None, runner)
    sys.stdout.write(render(blocks, scratch))
    return 0 if all(b["ok"] for b in blocks) else 1


if __name__ == "__main__":
    sys.exit(main())
