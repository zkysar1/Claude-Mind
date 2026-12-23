#!/usr/bin/env python3
"""Post-init aspiration check for /start Phase C (C10.5 assistant, C9.3 autonomous; rb-797).

When the user gave aspiration text in C3, C9 invokes /create-aspiration from-user.
That call has silently skipped before (rb-797), so Phase C counts the agent's
non-bootstrap aspirations afterwards. Both copies of the check had the model run
aspirations-read.sh into an inline counter (with stderr discarded, so a failed
read came out as a parse error rather than a verdict), pick one of three fixed
lines, and on a skip append a fixed audit row. This is the one copy.

  --c3-extracted yes and 0 non-bootstrap aspirations  verdict skip_detected: the
      loud warning line, and one row appended to
      world/audit-reports/start-c9-skip-detections.jsonl. Exit 3: re-invoke
      /create-aspiration from-user with the extracted text now, before C11
      (assistant) or before the C9.9 runner claim (autonomous).
  --c3-extracted yes and 1 or more                    verdict ok, exit 0
  --c3-extracted no                                   verdict not_needed, exit 0
  a failed read                                       verdict read_failed, exit 2:
      say so; the count is unknown, never 0.

Bootstrap aspirations are asp-001 and asp-003. Prints the line, or JSON with --json.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

BOOTSTRAP = frozenset({"asp-001", "asp-003"})
BEFORE = {"assistant": "before C11", "autonomous": "before the C9.9 runner claim"}


def _run(agent):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / "aspirations-read.sh", "--source", "agent", "--active-compact"),
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=180, env={**os.environ, "MIND_AGENT": agent})
    return proc.returncode, proc.stdout, proc.stderr


def count_nonboot(agent, run=None):
    rc, out, err = (run or _run)(agent)
    try:
        data = json.loads(out or "") if rc == 0 else None
    except ValueError:
        data = None
    asps = data if isinstance(data, list) else (data or {}).get("aspirations") if isinstance(data, dict) else None
    if not isinstance(asps, list):
        raise RuntimeError("aspirations-read.sh --source agent failed, rc=%s: %s" % (rc, (err or out or "").strip()[:160]))
    return sum(1 for a in asps if isinstance(a, dict) and a.get("id") not in BOOTSTRAP)


def audit_path():
    from _paths import WORLD_DIR
    if not WORLD_DIR:
        raise RuntimeError("WORLD_DIR is not resolved")
    return Path(WORLD_DIR) / "audit-reports" / "start-c9-skip-detections.jsonl"


def verify(agent, c3_extracted, mode, run=None, audit=None, now=None):
    res = {"agent": agent, "mode": mode, "c3_extracted": c3_extracted, "nonboot": None,
           "audit_row_written": False}
    try:
        n = count_nonboot(agent, run)
    except RuntimeError as e:
        res.update(verdict="read_failed", error=str(e),
                   line=f"▸ ⚠ POST-INIT CHECK COULD NOT READ the agent's aspirations: {e}. The count is unknown, not 0.")
        return res
    res["nonboot"] = n
    if not c3_extracted:
        res.update(verdict="not_needed",
                   line="Post-init verification: no user aspiration text extracted in C3, no verification needed.")
    elif n >= 1:
        res.update(verdict="ok", line=f"Post-init verification: {n} non-bootstrap aspiration(s) present — "
                                       "C9 landed user aspirations correctly.")
    else:
        res.update(verdict="skip_detected", line=(
            "▸ ⚠ POST-INIT WARNING: User provided aspiration text in C3 but agent has 0 non-bootstrap "
            "aspirations. C9 (/create-aspiration from-user) likely silent-skipped — rb-797 failure mode. "
            f"RE-INVOKE /create-aspiration from-user explicitly with the extracted text NOW {BEFORE[mode]}."))
        row = {"agent": agent, "detected_at": (now or datetime.now()).strftime("%Y-%m-%dT%H:%M:%S"),
               "c3_extracted": True, "nonboot_count": 0, "reason": "rb-797 silent-skip", "mode": mode}
        try:
            path = Path(audit) if audit else audit_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
            res["audit_row_written"] = True
        except (OSError, RuntimeError) as e:
            res["audit_error"] = str(e)
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--agent", required=True)
    ap.add_argument("--c3-extracted", required=True, choices=("yes", "no"))
    ap.add_argument("--mode", required=True, choices=sorted(BEFORE))
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    res = verify(a.agent, a.c3_extracted == "yes", a.mode)
    print(json.dumps(res, indent=2, ensure_ascii=False) if a.json else res["line"])
    return {"skip_detected": 3, "read_failed": 2}.get(res["verdict"], 0)


if __name__ == "__main__":
    sys.exit(main())
