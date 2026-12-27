#!/usr/bin/env python3
"""The five fixed reads of /fresh-eyes-review Phase 2.4-2.6b, in one call.

Phase 2.4-2.6b had the model make five reads, one per turn, in a fixed order
with no branch between them, resolving <META_DIR> by hand for the second. This
script makes the same reads through the same wrappers with the same arguments,
in the same order, and prints each one's output verbatim:

  2.4   bash core/scripts/curriculum-evaluate.sh
  2.4   tail -n 5 <META_DIR>/evolution-log.jsonl  (read here; META_DIR from _paths)
  2.5   wm-read.sh portfolio_health_signal
  2.6   team-state-read.sh --json | bash core/scripts/partner-snapshot.sh --detail
  2.6b  partner-beliefs.sh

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

Usage: fresh-eyes-briefing-reads.py
Exit 0 when every read succeeded, 1 when any failed (all still ran), 2 on usage.
"""
import datetime as dt
import os
import signal
import subprocess
import sys
from collections import deque
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

READ_TIMEOUT = 115
LOG_LINES = 5
INLINE_MAX = 8000
TOTAL_INLINE_MAX = 24000


def run(script, *args, input=None, timeout=READ_TIMEOUT):
    """Run one wrapper. Return (rc, stdout, stderr); rc is an int, or a string
    when the read did not finish ("timeout after Ns", "not run: <why>")."""
    from _runtime_bash import bash_cmd
    kw = {"start_new_session": True} if os.name != "nt" else {}
    try:
        p = subprocess.Popen(
            bash_cmd(SCRIPT_DIR / script, *args),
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


def reads(runner=run, meta=None):
    """The five reads in order. Each is {step, name, cmd, rc, ok, out, err};
    rc is the text the header shows ("rc 0", "rc timeout after 115s", ...)."""
    blocks = []

    def add(step, name, cmd, rc, out, err, ok=None):
        blocks.append({"step": step, "name": name, "cmd": cmd, "out": out, "err": err,
                       "rc": rc if ok is not None else f"rc {rc}",
                       "ok": rc == 0 if ok is None else ok})

    add("2.4", "curriculum-evaluate.sh", "bash core/scripts/curriculum-evaluate.sh",
        *runner("curriculum-evaluate.sh"))
    m, why = meta if meta is not None else meta_dir()
    add("2.4", "evolution-log.jsonl", f"tail -n {LOG_LINES} <META_DIR>/evolution-log.jsonl",
        *log_tail(m, why))
    add("2.5", "wm-read.sh", "wm-read.sh portfolio_health_signal",
        *runner("wm-read.sh", "portfolio_health_signal"))
    t_rc, t_out, t_err = runner("team-state-read.sh", "--json")
    s_rc, s_out, s_err = runner("partner-snapshot.sh", "--detail", input=t_out)
    err = (f"[team-state-read.sh stderr]\n{t_err}" if t_err else "") + s_err
    add("2.6", "partner-snapshot.sh", "team-state-read.sh --json | bash core/scripts/partner-snapshot.sh --detail",
        f"team-state-read.sh rc {t_rc}, partner-snapshot.sh rc {s_rc}", s_out, err,
        ok=t_rc == 0 and s_rc == 0)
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


def render(blocks, scratch=_scratch):
    failed = [f"{b['step']} {b['name']} ({b['rc']})" for b in blocks if not b["ok"]]
    lines = [f"fresh-eyes-briefing-reads: {len(blocks)} reads, {len(failed)} failed"
             + (": " + "; ".join(failed) if failed else "")]
    folder, why, shown = None, "", 0
    for i, b in enumerate(blocks, 1):
        head = f"=== {b['step']} {b['cmd']} ({b['rc']}{'' if b['ok'] else ' FAILED'}"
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


def main(argv=None, runner=run, meta=None, scratch=_scratch):
    argv = sys.argv[1:] if argv is None else argv
    if argv:
        print(f"usage: fresh-eyes-briefing-reads.sh (no arguments; got {' '.join(argv)})",
              file=sys.stderr)
        return 2
    blocks = reads(runner, meta)
    sys.stdout.write(render(blocks, scratch))
    return 0 if all(b["ok"] for b in blocks) else 1


if __name__ == "__main__":
    sys.exit(main())
