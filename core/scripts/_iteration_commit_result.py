"""_iteration_commit_result.py -- read what one iteration-commit.sh run did.

iteration-commit.sh prints {"commit_sha", "files_committed", ...} on stdout only when a
commit ran; it exits 0 also when there was nothing to commit, and "iteration commit
skipped" on stderr means rc 0 with no commit. Under --session-sid, every path it left
out is named on stderr as "  filtered (<why>): <path>". Callers: stop-closeout.py
lane_save and session-close-flush.py.
"""
from __future__ import annotations

import json
import re

_LEFT_OUT = re.compile(r"^\s+filtered \(([^)]+)\): (.+?)\s*$")


def parse(rc: int, stdout: str, stderr: str) -> dict:
    stdout, stderr = stdout or "", stderr or ""
    out = {"rc": rc, "sha": None, "files": 0, "skipped": rc == 0 and "iteration commit skipped" in stderr,
           "tail": (stderr or stdout).strip().splitlines()[-1:]}
    for line in reversed(stdout.splitlines()):
        if '"commit_sha"' in line:
            try:
                doc = json.loads(line)
                if doc.get("files_committed"):
                    out["sha"], out["files"] = doc.get("commit_sha"), len(doc["files_committed"])
            except ValueError:
                pass
            break
    left = []
    for line in stderr.splitlines():
        m = _LEFT_OUT.match(line)
        if m and (m.group(2), m.group(1)) not in {(p["path"], p["why"]) for p in left}:
            left.append({"path": m.group(2), "why": m.group(1)})
    out["left_out"] = left
    return out
