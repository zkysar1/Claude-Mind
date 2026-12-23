#!/usr/bin/env python3
"""Count one substantive assistant turn and say whether the cadence nudge is due.

/respond Step 7.6 (Mid-Session Cadence Nudge, encoding-triggers E4) had the
model run, by hand on every substantive turn: the mode and state reads, a read
of assistant_turn_count, the +1 and its write, the modulo-10 check, and at the
cadence a knowledge_debt read, its length, the debt-summary wording and an
execution-diary breadcrumb. The judgment of whether the turn WAS substantive
stays with the model; call this only when it was. It does the rest.

    bash core/scripts/assistant-turn-tick.sh [--cadence 10] [--dry-run]

Prints one JSON object:
  {"skipped": "<why>"}                       reader mode, or autonomous + RUNNING
  {"count": N, "nudge": null}                counted, below the cadence
  {"count": N, "nudge": "<line to end the response with>", "debt_count": D}
A null counter counts as 0. An unreadable one is NOT guessed: nothing is
written and the JSON carries "error". A failed write or diary append is
reported, never raised. Always exits 0.

/encode-session's terminal call resets assistant_turn_count to 0; that is
unchanged.
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

COUNTER = "assistant_turn_count"
DEBT = "knowledge_debt"
DEFAULT_CADENCE = 10


def _bash(script, *args):
    from _runtime_bash import bash_cmd
    return bash_cmd(script, *args)


def default_run(cmd, stdin=None):
    proc = subprocess.run(cmd, input=stdin, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


def skip_reason(mode, state):
    if mode == "reader":
        return "reader mode: no writes"
    if mode == "autonomous" and state == "RUNNING":
        return "autonomous loop running: it encodes on its own"
    return None


def parse_count(raw):
    val = json.loads(raw.strip() or "null")
    if val is None:
        return 0
    if isinstance(val, bool):
        raise ValueError("counter holds a boolean")
    return int(val)


def debt_count(raw):
    try:
        val = json.loads(raw.strip() or "null")
    except ValueError:
        return 0
    return len(val) if isinstance(val, list) else 0


def debt_summary(n):
    if n == 0:
        return "No knowledge_debt queued"
    if n == 1:
        return "1 knowledge_debt entry queued"
    return "%d knowledge_debt entries queued" % n


def nudge_line(count, n):
    return ("▸ %d substantive turns this session. %s. "
            "Consider `/encode-session` to flush in-flight learning to the tree."
            % (count, debt_summary(n)))


def tick(cadence=DEFAULT_CADENCE, dry_run=False, run=default_run):
    _, mode, _ = run(_bash("core/scripts/session-mode-get.sh"))
    _, state, _ = run(_bash("core/scripts/session-state-get.sh"))
    reason = skip_reason(mode.strip(), state.strip())
    if reason:
        return {"skipped": reason}

    rc, so, se = run(_bash("core/scripts/wm-read.sh", COUNTER, "--json"))
    try:
        if rc != 0:
            raise ValueError((se or so).strip()[-200:] or "wm-read rc %d" % rc)
        current = parse_count(so)
    except ValueError as exc:
        return {"error": "unreadable %s: %s" % (COUNTER, exc)}
    count = current + 1
    out = {"count": count, "nudge": None}
    if not dry_run:
        rc, so, se = run(_bash("core/scripts/wm-set.sh", COUNTER), str(count))
        if rc != 0:
            out["write_error"] = (se or so).strip()[-200:] or "wm-set rc %d" % rc
    if count % cadence != 0:
        return out

    rc, so, _ = run(_bash("core/scripts/wm-read.sh", DEBT, "--json"))
    n = debt_count(so) if rc == 0 else 0
    out["debt_count"] = n
    out["nudge"] = nudge_line(count, n)
    if not dry_run:
        entry = json.dumps({"entry_type": "observation",
                            "content": "Step 7.6 cadence nudge surfaced at turn %d with %d debt entries"
                                       % (count, n)})
        rc, so, se = run(_bash("core/scripts/execution-diary.sh", "append"), entry)
        if rc != 0:
            out["diary_error"] = (se or so).strip()[-200:] or "diary rc %d" % rc
    return out


def main(argv=None, run=default_run):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cadence", type=int, default=DEFAULT_CADENCE)
    ap.add_argument("--dry-run", action="store_true", help="read only; write nothing")
    args = ap.parse_args(argv)
    print(json.dumps(tick(max(1, args.cadence), args.dry_run, run), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
