#!/usr/bin/env python3
"""The fixed calls that open every /replay (Step 1), in one call.

/replay Step 1 had the model make four calls in a fixed order with nothing to
decide between them. This script makes the same calls through the same
wrappers with the same arguments, in the same order:

  candidates  pipeline-read.sh --replay-candidates, its stdout saved byte for
              byte to --pool-out FILE (the pool the draw reads). The pool is
              never printed: only its byte count.
  batch       replay-batch.sh --pool FILE [--category CAT] [--n N]
  experience  experience-read.sh --type goal_execution --most-retrieved 10 --summary
  experience  experience-read.sh --type hypothesis_formation --most-retrieved 10 --summary

It parses nothing and filters nothing: every block is the call's own output.
Which experience records to replay beside the picks stays with the model.

Saving the pool is a write. The file is written whatever the read's exit code,
as the shell redirect wrote it, so a stale pool from an earlier run cannot be
read as this one. If the write fails, `pool: not saved (<reason>)` is printed
and nothing is drawn from a pool that was not saved. A candidate read that
fails is `candidates: not read (<reason>)`, and the draw is skipped
(`batch: not drawn (...)`), never run on a failed read's output. The draw
itself refuses an empty or non-JSON pool with rc 1, as it does today, which
prints as `batch: not drawn (rc 1)` with its stderr, never as an empty batch.
An experience read that fails is `<step>: not read (<reason>)` with its
stderr, never an empty list; one that exits 0 and prints nothing is "none",
as the skill reads it. The experience reads run whatever the pool steps did.

Each call has its own CALL_TIMEOUT (just under the tool's 120 s default each
had as its own call); on timeout the call's whole process group is killed.

Usage: replay-open.py --pool-out FILE [--category CAT] [--n N] | --selftest
Exit 0 when every step succeeded, 1 when any failed (the others still ran),
2 on usage.
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

CALL_TIMEOUT = 115
EXPERIENCE_TYPES = ("goal_execution", "hypothesis_formation")


def run(script, *args, timeout=CALL_TIMEOUT):
    """Run one wrapper. Return (rc, stdout, stderr); rc is an int, or a string
    when the call did not finish ("timeout after Ns", "not run: <why>").
    stdout is decoded by hand, so no newline is translated."""
    from _runtime_bash import bash_cmd  # guard-580/581: never a bare "bash"
    kw = {"start_new_session": True} if os.name != "nt" else {}
    try:
        p = subprocess.Popen(bash_cmd(SCRIPT_DIR / script, *args), stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw)
    except Exception as exc:
        return f"not run: {exc}", "", ""
    try:
        out, err = p.communicate(timeout=timeout)
        rc = p.returncode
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
            out = err = b""
        rc = f"timeout after {timeout}s"
    dec = lambda b: (b or b"").decode("utf-8", "replace")  # noqa: E731
    return rc, dec(out), dec(err)


def save(path, text):
    """Write the pool as the redirect did: truncate, then the read's stdout."""
    try:
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        return ""
    except OSError as exc:
        return f"{type(exc).__name__}: {exc}"


def steps(pool_out, category=None, n=None, runner=run, saver=save):
    """Every step in order. Each is {name, cmd, ok, lines}."""
    blocks = []

    def add(name, cmd, ok, lines):
        blocks.append({"name": name, "cmd": cmd, "ok": ok, "lines": lines})

    def stderr(err):
        return ["--- stderr ---", err.rstrip("\n")] if err.strip() else []

    rc, out, err = runner("pipeline-read.sh", "--replay-candidates")
    read_ok = rc == 0
    lines = [] if read_ok else [f"candidates: not read (rc {rc})"]
    why = saver(pool_out, out)
    if why:
        lines.append(f"pool: not saved ({why})")
    else:
        lines.append(f"pool: saved to {pool_out} ({len(out.encode('utf-8'))} bytes"
                     + ("" if read_ok else ", from the failed read") + ")")
    add("candidates", f"pipeline-read.sh --replay-candidates (rc {rc})", read_ok and not why,
        lines + stderr(err))

    flags = [*(["--category", category] if category else []), *(["--n", str(n)] if n is not None else [])]
    cmd = " ".join(["replay-batch.sh", "--pool", str(pool_out), *flags])
    if why or not read_ok:
        reason = "the pool was not saved" if why else "the candidate read failed"
        add("batch", f"{cmd} (not run)", False, [f"batch: not drawn ({reason})"])
    else:
        rc, out, err = runner("replay-batch.sh", "--pool", str(pool_out), *flags)
        if rc == 0:
            add("batch", f"{cmd} (rc 0)", True, [out.rstrip("\n")] + stderr(err))
        else:
            add("batch", f"{cmd} (rc {rc})", False,
                [f"batch: not drawn (rc {rc})"] + ([out.rstrip("\n")] if out.strip() else []) + stderr(err))

    for typ in EXPERIENCE_TYPES:
        args = ("--type", typ, "--most-retrieved", "10", "--summary")
        rc, out, err = runner("experience-read.sh", *args)
        cmd = f"experience-read.sh {' '.join(args)} (rc {rc})"
        if rc == 0:
            body = [out.rstrip("\n")] if out.strip() else ["(nothing printed: none)"]
            add(typ, cmd, True, body + stderr(err))
        else:
            add(typ, cmd, False, [f"{typ}: not read (rc {rc})"]
                + ([out.rstrip("\n")] if out.strip() else []) + stderr(err))
    return blocks


def render(blocks):
    failed = [b["name"] for b in blocks if not b["ok"]]
    out = [f"replay-open: {len(blocks)} steps, {len(failed)} failed"
           + (": " + ", ".join(failed) if failed else "")]
    for b in blocks:
        out.append(f"=== {b['name']}: {b['cmd']}{'' if b['ok'] else ' FAILED'} ===")
        out.extend(b["lines"])
    return "\n".join(out) + "\n"


def _selftest():
    calls = []

    def runner(script, *args, timeout=CALL_TIMEOUT):
        calls.append((script, args))
        if script == "pipeline-read.sh":
            return 0, '[{"id": "h1"}]\n', ""
        if script == "replay-batch.sh":
            return 0, '{"picks": []}\n', ""
        return 1, "", "store unreadable\n"

    with tempfile.TemporaryDirectory() as d:
        pool = Path(d) / "replay-pool.json"
        blocks = steps(pool, n=3, runner=runner)
        assert pool.read_bytes() == b'[{"id": "h1"}]\n', pool.read_bytes()
    assert calls[1] == ("replay-batch.sh", ("--pool", str(pool), "--n", "3")), calls
    assert [b["ok"] for b in blocks] == [True, True, False, False], blocks
    assert "goal_execution: not read (rc 1)" in render(blocks)
    print("replay-open selftest OK")
    return 0


def main(argv=None, runner=run, saver=save):
    ap = argparse.ArgumentParser(description="Open /replay Step 1: save the pool, draw, "
                                             "and read the two experience lists.")
    ap.add_argument("--pool-out", help="file the candidate pool is saved to (the draw reads it)")
    ap.add_argument("--category", help="passed to replay-batch.sh (/replay --category)")
    ap.add_argument("--n", type=int, help="passed to replay-batch.sh (max_replay_items)")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        return _selftest()
    if not a.pool_out:
        ap.print_usage(sys.stderr)
        print("replay-open: --pool-out FILE is required", file=sys.stderr)
        return 2
    blocks = steps(a.pool_out, a.category, a.n, runner, saver)
    sys.stdout.write(render(blocks))
    return 0 if all(b["ok"] for b in blocks) else 1


if __name__ == "__main__":
    sys.exit(main())
