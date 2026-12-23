#!/usr/bin/env python3
"""The fixed retrieval calls of every goal execution (execute digest Steps 3-4b), in one call.

The digest had the model send three calls whose arguments all come from the goal and the
primary_nodes list it chose in Step 2, none reading another's output. This runs the same
three scripts with the same arguments, in the same order:

  1. tree-retrieval-bump.sh --keys <tree-nodes>   (Step 3; skipped when the list is empty)
  2. retrieve.sh --supplementary-only --category C --goal G --tree-nodes "<tree-nodes>"
     (Step 4). It writes retrieval-session.json and fires the Step 4a commons hook, whose
     verdict it prints on stderr: that stderr is passed through to this script's stderr.
     retrieve.sh still adds --read-only itself in reader/assistant mode.
  3. strategy-apply.sh --goal G --source S --increment   (Step 4b)

Each part runs through bash_cmd with its own timeout, and no part's failure stops another.

Stdout is one JSON object:
  {"bump": <its JSON>, "bump_rc", "retrieve": <its JSON>, "retrieve_rc",
   "strategy": <its JSON>, "strategy_rc", "errors": {part: message}}
A part whose output is not a JSON object is null, never an empty result, and has an
`errors` entry, so an unread store never reads as "no guardrails apply". Each `errors`
entry is also printed on stderr as "execute-retrieve: <part>: <message>":
  not run (<reason>)   the script could not be started
  unknown (<reason>)   it timed out (it may have written: do not resend a bump), or it
                       exited 0 with output that is not a JSON object
  rc=N: <stderr tail>  it exited non-zero (its JSON, when it printed any, is kept)
A skipped bump reads {"result": "skipped", "reason": "no --tree-nodes"} with bump_rc null.

Exit code: retrieve.sh's, so the call fails exactly when Step 4's retrieval did (0, 1, 7
...). 7 also when retrieve.sh did not finish or exited 0 with output that is not a JSON
object: do not treat this consult as performed (retrieve.sh's own exit 7 for an empty
body). 2 on bad arguments.

Usage:
  execute-retrieve.sh --goal G --source world|agent --category C [--tree-nodes k1,k2]
  execute-retrieve.sh --selftest   (stub scripts in a temp dir; writes nothing else)
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

# retrieve.sh bounds each daemon call at 240 s and retries once through autospawn;
# tree-retrieval-bump.py bounds its tree write at 120 s.
TIMEOUTS = {"bump": 180, "retrieve": 600, "strategy": 300}
UNREADABLE_RETRIEVE_RC = 7


def make_runner(script_dir=SCRIPT_DIR):
    def run(script: str, args: list, timeout: int) -> subprocess.CompletedProcess:
        from _runtime_bash import bash_cmd  # guard-580/581: never a bare "bash"
        # _platform.sh exported MSYS_NO_PATHCONV=1 for this script's own start. retrieve.sh does not
        # source it: with the flag inherited, its record-prov call hands a Windows python /c/... and
        # the consultation is never recorded.
        env = {k: v for k, v in os.environ.items() if k != "MSYS_NO_PATHCONV"}
        return subprocess.run(bash_cmd(Path(script_dir) / script, *args), capture_output=True,
                              text=True, encoding="utf-8", errors="replace", env=env,
                              timeout=timeout)
    return run


def parse_keys(text):
    """Comma-separated keys, stripped, empties dropped, first occurrence kept."""
    seen = []
    for part in (text or "").split(","):
        k = part.strip()
        if k and k not in seen:
            seen.append(k)
    return seen


def _tail(text, n=300):
    text = (text or "").strip()
    return text[-n:] if text else "no stderr"


def _part(run, name, script, args, timeouts):
    """(parsed JSON object or None, rc or None, stderr, error message or None)."""
    timeout = timeouts[name]
    try:
        proc = run(script, args, timeout)
    except subprocess.TimeoutExpired:
        return None, None, "", f"unknown (timed out after {timeout}s)"
    except Exception as exc:  # noqa: BLE001 - one part's failure never stops another
        return None, None, "", f"not run ({type(exc).__name__}: {str(exc)[:200]})"
    rc, out, err = proc.returncode, proc.stdout or "", proc.stderr or ""
    try:
        val = json.loads(out)
    except ValueError:
        val = None
    if not isinstance(val, dict):
        val = None
    if rc != 0:
        return val, rc, err, f"rc={rc}: {_tail(err)}"
    if val is None:
        return None, rc, err, "unknown (rc=0, output is not a JSON object)"
    return val, rc, err, None


def retrieve_all(goal, source, category, tree_nodes, run=None, timeouts=None):
    """(result dict, retrieve.sh's stderr, exit code)."""
    run = run or make_runner()
    timeouts = timeouts or TIMEOUTS
    keys = ",".join(parse_keys(tree_nodes))
    out: dict = {"errors": {}}

    if keys:
        val, rc, _err, msg = _part(run, "bump", "tree-retrieval-bump.sh", ["--keys", keys],
                                   timeouts)
    else:
        val, rc, msg = {"result": "skipped", "reason": "no --tree-nodes"}, None, None
    out["bump"], out["bump_rc"] = val, rc
    if msg:
        out["errors"]["bump"] = msg

    val, rc, retrieve_err, msg = _part(
        run, "retrieve", "retrieve.sh",
        ["--supplementary-only", "--category", category, "--goal", goal, "--tree-nodes", keys],
        timeouts)
    out["retrieve"], out["retrieve_rc"] = val, rc
    if msg:
        out["errors"]["retrieve"] = msg
    if rc is None or (rc == 0 and val is None):
        code = UNREADABLE_RETRIEVE_RC
    else:
        code = rc

    val, rc, _err, msg = _part(run, "strategy", "strategy-apply.sh",
                               ["--goal", goal, "--source", source, "--increment"], timeouts)
    out["strategy"], out["strategy_rc"] = val, rc
    if msg:
        out["errors"]["strategy"] = msg
    return out, retrieve_err, code


def emit(out, retrieve_err, stdout=None, stderr=None) -> None:
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    if retrieve_err:
        stderr.write(retrieve_err if retrieve_err.endswith("\n") else retrieve_err + "\n")
    for part, msg in out["errors"].items():
        stderr.write(f"execute-retrieve: {part}: {msg}\n")
    stdout.write(json.dumps(out, ensure_ascii=False) + "\n")


def selftest() -> int:
    stubs = {
        "tree-retrieval-bump.sh": 'echo "bump $*" >&2; echo \'{"result": "ok", "bumped": {"a": 2}, '
                                  '"not_found": []}\'',
        "retrieve.sh": 'echo "[commons] verdict" >&2; echo \'{"reasoning_bank": [], '
                       '"guardrails": [{"id": "guard-1"}]}\'',
        "strategy-apply.sh": 'echo "goal unreadable" >&2; exit 1',
    }
    with tempfile.TemporaryDirectory() as tmp:
        for name, body in stubs.items():
            (Path(tmp) / name).write_text("#!/usr/bin/env bash\n" + body + "\n", encoding="utf-8")
        out, err, code = retrieve_all("g-1-1", "world", "framework", "a, a,b",
                                      run=make_runner(tmp))
        assert code == 0, (code, out)
        assert out["bump"]["bumped"] == {"a": 2} and out["bump_rc"] == 0, out
        assert out["retrieve"]["guardrails"] == [{"id": "guard-1"}], out
        assert "[commons] verdict" in err, err
        assert out["strategy"] is None and out["strategy_rc"] == 1, out
        assert out["errors"] == {"strategy": "rc=1: goal unreadable"}, out
        out, _, code = retrieve_all("g-1-1", "world", "framework", "", run=make_runner(tmp))
        assert out["bump"]["result"] == "skipped" and out["bump_rc"] is None and code == 0, out
        (Path(tmp) / "retrieve.sh").write_text("#!/usr/bin/env bash\necho not-json\n",
                                               encoding="utf-8")
        out, _, code = retrieve_all("g-1-1", "agent", "framework", "a", run=make_runner(tmp))
        assert code == UNREADABLE_RETRIEVE_RC and out["retrieve"] is None, out
        assert out["errors"]["retrieve"].startswith("unknown"), out
        assert out["bump_rc"] == 0, out
    print("execute-retrieve selftest: OK (3 cases)")
    return 0


def main(argv=None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if argv == ["--selftest"]:
        return selftest()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--goal", required=True)
    ap.add_argument("--source", required=True, choices=["world", "agent"])
    ap.add_argument("--category", required=True)
    ap.add_argument("--tree-nodes", default="")
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    out, retrieve_err, code = retrieve_all(args.goal, args.source, args.category,
                                           args.tree_nodes)
    emit(out, retrieve_err)
    return code


if __name__ == "__main__":
    from _stdio import reconfigure_stdio
    reconfigure_stdio()
    sys.exit(main())
