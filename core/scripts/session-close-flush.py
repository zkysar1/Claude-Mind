#!/usr/bin/env python3
"""session-close-flush.py -- encode-session Phase Final.5 in one call: commit, publish, read back.

  session-close-flush.sh --goal-id <id> --title "<t>" [--at-stop] [--no-readback]
                         [--trailer "<line>"] [--json]

1. Commit: iteration-commit.sh --goal-id <id> --title <t> --outcome deep --type chore
   --repo <PROJECT_ROOT> --session-sid $MIND_SID (this session's churn only; --outcome
   deep because the script no-ops on routine), plus --trailer "<line>" when given
   (g-378-19406). The paths it left out are listed.
2. Publish: session-close-push.sh --commit <the sha step 1 printed>, or with no --commit
   when step 1 committed nothing, so nothing unpublished goes out on its behalf.
3. Read back: mirror-integrity-check.sh once (rc 0 OK, 1 DRIFT or WEDGED, 2 blind,
   3 PULL-FAILING; it exits 0 "n/a" off own-cloud).

With --at-stop, steps 1 and 2 run only where `git remote get-url origin` succeeds; step 3
runs either way. It prints one line per step, `git status --porcelain` after the commit,
then the JSON, and always exits 0 (2 on bad arguments): a failed step never blocks the
caller's terminal call. Whose each node in a readback finding is, and any repair, stay
with the caller.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _iteration_commit_result  # noqa: E402
from _paths import PROJECT_ROOT  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent
READBACK = {0: "OK", 1: "DRIFT or WEDGED", 2: "blind (not clean)", 3: "PULL-FAILING"}


def _run(cmd: list[str], timeout: int = 600) -> subprocess.CompletedProcess:
    if cmd and cmd[0].endswith(".sh"):
        cmd = bash_cmd(SCRIPTS / cmd[0], *cmd[1:])
    # _platform.sh exported MSYS_NO_PATHCONV=1 for this script's own start. A child wrapper that inherits
    # it hands its /c/... path to Windows python unconverted, and the read-back goes blind (rb-103455).
    env = {k: v for k, v in os.environ.items() if k != "MSYS_NO_PATHCONV"}
    try:
        return subprocess.run(cmd, cwd=str(PROJECT_ROOT), capture_output=True, text=True, timeout=timeout,
                              env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(cmd, 124, "", str(e))


def flush(goal_id: str, title: str, at_stop: bool = False, readback: bool = True,
          run=_run, sid: str | None = None, repo: str | None = None,
          trailer: str | None = None) -> dict:
    repo = repo or str(PROJECT_ROOT)
    sid = os.environ.get("MIND_SID", "") if sid is None else sid
    out = {"remote": True, "commit": None, "porcelain": None, "push": None, "readback": None}
    if at_stop:
        out["remote"] = run(["git", "-C", repo, "remote", "get-url", "origin"], 30).returncode == 0
    if out["remote"]:
        c = run(["iteration-commit.sh", "--goal-id", goal_id, "--title", title, "--outcome", "deep",
                 "--type", "chore", "--repo", repo, "--session-sid", sid]
                + (["--trailer", trailer] if trailer else []), 300)
        out["commit"] = _iteration_commit_result.parse(c.returncode, c.stdout, c.stderr)
        st = run(["git", "-C", repo, "status", "--porcelain"], 60)
        out["porcelain"] = [ln for ln in (st.stdout or "").splitlines() if ln.strip()] if st.returncode == 0 else None
        pargs = ["session-close-push.sh"] + (["--commit", out["commit"]["sha"]] if out["commit"]["sha"] else [])
        p = run(pargs, 600)
        out["push"] = {"rc": p.returncode, "commit": out["commit"]["sha"],
                       "tail": (p.stdout or p.stderr or "").strip().splitlines()[-3:]}
    if readback:
        r = run(["mirror-integrity-check.sh"], 900)
        out["readback"] = {"rc": r.returncode, "verdict": READBACK.get(r.returncode, "unknown exit code"),
                           "lines": (r.stdout or r.stderr or "").strip().splitlines()[-12:]}
    return out


def _lines(out: dict) -> list[str]:
    lines = []
    if not out["remote"]:
        lines.append("▸ no origin remote: commit and publish skipped (--at-stop)")
    c = out["commit"]
    if c:
        what = f"committed {c['files']} file(s) as {c['sha'][:12]}" if c["sha"] else (
            "skipped" if c["skipped"] else f"no commit (rc={c['rc']})")
        lines.append(f"▸ commit: {what}" + (f"; left out {len(c['left_out'])}: "
                     + ", ".join(f"{p['path']} ({p['why']})" for p in c["left_out"][:8]) if c["left_out"] else ""))
        if c["rc"]:
            lines.append(f"  {' '.join(c['tail'])}")
    if out["porcelain"]:
        lines.append(f"▸ still uncommitted: {len(out['porcelain'])} path(s)")
    if out["push"]:
        lines.append(f"▸ publish: rc={out['push']['rc']}" + ("" if out["push"]["commit"] else " (no --commit: nothing of this step's to ship)"))
    if out["readback"]:
        lines.append(f"▸ readback: rc={out['readback']['rc']} {out['readback']['verdict']}")
    return lines


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--goal-id", required=True)
    ap.add_argument("--title", required=True)
    ap.add_argument("--at-stop", action="store_true")
    ap.add_argument("--no-readback", action="store_true")
    ap.add_argument("--trailer", help="one more last line for the commit message")
    ap.add_argument("--json", action="store_true", help="print only the JSON")
    try:
        args = ap.parse_args(argv)
    except SystemExit:
        return 2
    out = flush(args.goal_id, args.title, args.at_stop, not args.no_readback, trailer=args.trailer)
    if not args.json:
        print("\n".join(_lines(out)))
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
