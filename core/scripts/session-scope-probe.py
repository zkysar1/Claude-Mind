#!/usr/bin/env python3
"""The /encode-session Phase 1 state probes in one call (git, stash, mirror integrity, aspirations).

encode-session Phase 1 had the model run five probes one by one (git status,
git log, git diff --stat, mirror-integrity-check.sh --no-drift, aspirations-read.sh
--summary) and read each against about 2 KB of fixed notes, including in the
--quick --at-stop pass that runs inside /stop's reserve. This runs them and puts
the notes' fixed rules into the output:

  blind spots  world/ and meta/ are external and gitignored, so git emits no
               line for them, ever (g-115-3392): an empty status is not an empty
               session, and in-context memory is the only scope source there.
               `git -C "$WORLD_PATH" status` resolves to the parent repo and reads
               0 lines at rc 0, so it is not a probe either.
  stash        stashed work is invisible to status (g-115-6265, guard-3796). The
               stash list is always read, and an untracked test whose
               implementation exists nowhere in the tree is flagged as the
               fingerprint of work a partner stashed. Recover with
               `git stash apply` (3-way, keeps the stash), never `git apply`.
  mirror       own-cloud only (n/a elsewhere). Exit code = the check's: 0 ok or
               n/a; 1 WEDGED or DRIFT, repair before Lane 1 writes into a frozen
               file (class-B files: /reconcile-owncloud-conflicts; tree nodes:
               guard-4778's fenced mirror_put, rb-9443); 2 indeterminate, blind
               not clean (guard-1947); 3 PULL-FAILING, leave the listed paths
               unedited until they pull. The exit code is the gate (guard-399).

  root cruft   top-level untracked files and folders in session-temp shapes (temp*,
               tmp*, scratch*, list_*, *ground_truth*), from the same status lines
               (read with core.quotePath=false, so a name is its real spelling), for
               Phase Final's one Proposals entry. A Bash mkdir, heredoc or redirect
               makes them past the L1 hook, which sees only Write/Edit. A folder is
               listed once it holds a file git does not ignore: git prints no line
               for one that holds none. An unreadable status gives None, printed
               "not checked", never a list.

A git or script call that fails is reported "unreadable", never as empty.
Prints JSON with --json, else a short text block. Reading working memory and
scoping from the conversation stay with the model.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

BLIND = ("world/ and meta/ are external and gitignored: git shows nothing for them, "
         "so scope them from the conversation")
MIRROR = {0: ("ok", "nothing to do (or not an own-cloud box)"),
          1: ("WEDGED", "repair before Lane 1 writes more edits: class-B files /reconcile-owncloud-conflicts, "
                        "tree nodes guard-4778's fenced mirror_put (rb-9443)"),
          2: ("INDETERMINATE", "blind, not clean: do not read it as healthy (guard-1947)"),
          3: ("PULL-FAILING", "fleet edits to the listed paths are not reaching this box: leave them unedited "
                              "until they pull")}
TEST_RE = re.compile(r"(?:^|/)tests/test_([A-Za-z0-9_]+)\.py$")
ROOT_SHAPES = ("temp*", "tmp*", "scratch*", "list_*", "*ground_truth*")


def _run(argv, script=False):
    if script:
        from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
        argv = bash_cmd(SCRIPT_DIR / argv[0], *argv[1:])
    # _platform.sh exported MSYS_NO_PATHCONV=1 for this script's own start. A child wrapper that inherits
    # it hands its /c/... path to Windows python unconverted, and the mirror check goes blind (rb-103455).
    env = {k: v for k, v in os.environ.items() if k != "MSYS_NO_PATHCONV"}
    try:
        proc = subprocess.run(argv, cwd=str(PROJECT_ROOT), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=300, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, "", str(e)
    return proc.returncode, proc.stdout, proc.stderr


def _lines(text):
    return [ln for ln in (text or "").splitlines() if ln.strip()]


def _git(run, *args):
    rc, out, err = run(["git", *args])
    if rc != 0:
        return {"unreadable": f"git {' '.join(args)} rc={rc}: {(err or '').strip()[:160]}"}
    return {"lines": _lines(out)}


def has_implementation(name, root=PROJECT_ROOT):
    stems = {name, name.replace("_", "-")}
    for base in (Path(root) / "core" / "scripts", Path(root) / "core" / "scripts" / "gates"):
        for stem in stems:
            if any((base / f"{stem}{ext}").exists() for ext in (".py", ".sh")):
                return True
    return False


def untracked_without_impl(status_lines, exists=has_implementation):
    out = []
    for line in status_lines:
        if not line.startswith("?? "):
            continue
        path = line[3:].strip().strip('"')
        m = TEST_RE.search(path)
        if m and not exists(m.group(1)):
            out.append(path)
    return out


def root_cruft(status_lines):
    out = []
    for line in status_lines:
        path = line[3:].strip().strip('"') if line.startswith("?? ") else ""
        name = path[:-1] if path.endswith("/") else path  # git prints an untracked folder as `tmp_dir/`
        if name and "/" not in name and any(fnmatch.fnmatchcase(name.lower(), s) for s in ROOT_SHAPES):
            out.append(path)
    return out


def probe(run=None, log_n=10, mirror=True, exists=has_implementation):
    run = run or _run
    status = _git(run, "-c", "core.quotePath=false", "status", "--short")
    res = {"git": {"status": status, "log": _git(run, "log", "--oneline", f"-{log_n}"),
                   "diff_stat": _git(run, "diff", "--stat"), "stash": _git(run, "stash", "list")},
           "blind": [BLIND]}
    res["untracked_without_impl"] = untracked_without_impl(status.get("lines", []), exists)
    res["root_cruft"] = root_cruft(status["lines"]) if "lines" in status else None
    if mirror:
        rc, out, err = run(["mirror-integrity-check.sh", "--no-drift"], script=True)
        verdict, action = MIRROR.get(rc, ("INDETERMINATE", "unknown exit code: treat as blind"))
        lines = _lines(out) + _lines(err)
        if rc == 0 and any("n/a" in ln for ln in lines):
            verdict = "n/a"
        res["mirror"] = {"rc": rc if rc is not None else 2, "verdict": verdict, "action": action,
                         "lines": lines[-8:]}
    else:
        res["mirror"] = None
    rc, out, err = run(["aspirations-read.sh", "--summary"], script=True)
    res["aspirations_summary"] = (_lines(out) if rc == 0 else
                                  {"unreadable": f"aspirations-read.sh --summary rc={rc}: {(err or '').strip()[:160]}"})
    return res


def exit_code(res):
    m = res.get("mirror")
    return int(m["rc"]) if m and m["rc"] in (0, 1, 2, 3) else (2 if m else 0)


def text(res):
    g = res["git"]

    def show(part, n=None):
        if "unreadable" in part:
            return ["  UNREADABLE: " + part["unreadable"]]
        lines = part["lines"][:n] if n else part["lines"]
        return ["  " + ln for ln in lines] or ["  (none)"]

    out = ["git status:"] + show(g["status"]) + ["git log:"] + show(g["log"]) + ["diff --stat:"]
    out += show(g["diff_stat"]) + ["stash list:"] + show(g["stash"])
    if res["untracked_without_impl"]:
        out.append("untracked tests with no implementation in the tree (stashed work? guard-3796): "
                   + ", ".join(res["untracked_without_impl"]))
    if res["root_cruft"] is None:
        out.append("root cruft: not checked (git status unreadable)")
    elif res["root_cruft"]:
        out.append("root cruft (Phase Final Proposals): " + ", ".join(res["root_cruft"]))
    out.append("blind: " + res["blind"][0])
    if res["mirror"]:
        m = res["mirror"]
        out.append(f"mirror-integrity: rc={m['rc']} {m['verdict']} — {m['action']}")
    asp = res["aspirations_summary"]
    out += ["aspirations:"] + (["  UNREADABLE: " + asp["unreadable"]] if isinstance(asp, dict)
                               else ["  " + ln for ln in asp] or ["  (none)"])
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--log-n", type=int, default=10)
    ap.add_argument("--no-mirror", action="store_true")
    a = ap.parse_args(argv)
    res = probe(log_n=a.log_n, mirror=not a.no_mirror)
    print(json.dumps(res, indent=2, ensure_ascii=False) if a.json else text(res))
    return exit_code(res)


if __name__ == "__main__":
    sys.exit(main())
