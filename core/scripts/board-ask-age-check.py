#!/usr/bin/env python3
"""Board-ask aging -- bash-enforced precheck Phase 0.5b.2c (-d).

Reads the coordination board and sorts every ask addressed to a local agent onto
the ladder in board_ask_aging.py: surfaced at 4 h unhandled, takeable by any
agent at 8 h under a unit_claim lease, counted (not alarmed) once it is older
than the 72 h triage window. The sibling lanes are inbox-alert-age-check (an
inbox alert) and handoff-aging-check (a handoff goal); this one ages the third
thing that sat unwatched, a post addressed to an agent that the agent never
disposed of (g-115-12248-c lists them, nothing aged them).

FINDINGS (what the always-run battery reads, top-level keys only):
  own_aging_count          asks addressed to THIS agent, unhandled and
                           unanswered, 4 h or older. The agent's own backlog:
                           board-triage.sh scan lists them.
  takeover_eligible_count  asks addressed to OTHER agents, 8 h or older, with
                           no handled receipt, no reply and no live lease from
                           any of their addressees. Take one with
                           ``board-triage.sh take --msg-id <id>``.
Everything else is observability: fleet_aging_count, taken_count,
beyond_reach_count (the standing backlog past the window), answered_count.

MERGE-WEDGE PASS (g-378-18896). A worker Body's merge-wedge escalation names no
addressee, so none of the rows above can hold it. merge_wedge_aging.py ages
those posts from the same board read; wedge_unanswered_count is the number past
its threshold with no reply and no Unblock, and under --apply each gets a HIGH
Unblock and a reply (wedge_filed), or a note on its open one (wedge_bumped).
The pass writes nothing when an input read failed.

FLEET-MANAGER SURFACE. Under --apply this lane posts ONE ``ask-aged`` digest to the
coordination board, shared and durable across agents like handoff-aging-check's
cooldown (the post IS the cooldown record); no field of another agent's private
state is touched. The fleet-manager check-in (asp-353, g-353-127) does not read
that tag by itself: its procedure reads the board for the actor a closing-set defer
awaits (step 3c) and posts a status line (step 7). It is pointed at the digest by a
progress_note line on that goal (marker ask-aged-surface-zeta-20261021), and whether
it acts on it is measured, not assumed. Report-only without --apply.

FAIL-OPEN, NEVER FAIL-CLEAN. A board, receipt or lease read that could not be
made goes into ``failed`` (the battery treats a non-empty ``failed`` as a finding
AND an error), because the empty result it would otherwise leave reads as a
clean board; no digest is posted from a partial read. Exit code is always 0.

Usage: board-ask-age-check.py [--apply] [--agent NAME]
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
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import board_ask_aging as aging  # noqa: E402
import board_triage  # noqa: E402
import merge_wedge_aging  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402

CHANNEL = "coordination"


def _post_digest(text):
    """Post the digest; returns (ok, detail). The message goes via STDIN."""
    try:
        proc = subprocess.run(
            bash_cmd(str(SCRIPT_DIR / "board-post.sh"), "--channel", CHANNEL,
                     "--type", "status", "--tags", aging.DIGEST_TAG),
            input=text, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=30)
    except (subprocess.TimeoutExpired, OSError) as exc:
        return False, "board-post.sh {}".format(type(exc).__name__)
    if proc.returncode != 0:
        return False, "board-post.sh rc={}: {}".format(
            proc.returncode, (proc.stderr or "").strip()[:200])
    return True, "posted"


def run(args, now=None, inputs=None, post=None, wedge_io=None):
    """The lane. *inputs*, *post* and *wedge_io* are the test seams (a canned board,
    a fake poster, a fake goal store); the defaults read and write the real one."""
    cfg = aging.load_config()
    now = now or datetime.now()
    if inputs is None:
        inputs = aging.gather_inputs(CHANNEL, cfg)
    me = args.agent or os.environ.get("MIND_AGENT", "")
    report = aging.build_report(
        inputs["posts"], inputs["roster"], inputs["handled"], inputs["claims"],
        now, cfg, me, board_triage.scan, board_triage.is_ask,
        inputs["lease_hours"])
    failed = list(inputs["failed"])

    digest = {"posted": False, "reason": "dry_run"}
    rows = aging.digest_rows(report["index"])
    if args.apply:
        if not rows:
            digest["reason"] = "nothing aged"
        elif failed:
            # The rows were sorted from a partial read (no receipts reads every
            # ask as unhandled, no leases reads every ask as free): posting them
            # would put that guess on the shared board. ``failed`` still reports.
            digest["reason"] = "inputs_failed"
        elif aging.recent_digest(inputs["posts"], now,
                                 cfg["digest_cooldown_hours"]):
            digest["reason"] = "cooldown"
        else:
            ok, detail = (post or _post_digest)(aging.digest_text(report, cfg))
            digest = {"posted": ok, "reason": detail, "rows": len(rows)}
            if not ok:
                failed.append("digest: " + detail)

    wedge = merge_wedge_aging.run_pass(
        inputs["posts"], now, args.apply and not inputs["failed"],
        roster=inputs["roster"], io=wedge_io)
    failed += wedge.pop("failed")

    payload = {k: v for k, v in report.items() if k != "index"}
    payload.update(wedge)
    payload.update({
        "mode": "apply" if args.apply else "dry_run",
        "checked_at": now.strftime("%Y-%m-%dT%H:%M:%S"),
        "self_agent": me,
        "thresholds": {k: cfg[k] for k in (
            "aging_hours", "takeover_hours", "window_hours", "lookback_hours")},
        "posts_read": len(inputs["posts"]),
        "roster": inputs["roster"],
        "digest": digest,
        "failed": failed,
    })
    return payload


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--apply", action="store_true",
                    help="Post the shared ask-aged digest and file Unblocks for "
                         "unanswered merge wedges (default: report only).")
    ap.add_argument("--agent", default=None,
                    help="Self agent (default: $MIND_AGENT).")
    args = ap.parse_args()
    try:
        payload = run(args)
    except Exception as exc:  # fail-open: this lane must never block the loop
        sys.stderr.write("board-ask-age-check: {}: {}\n".format(
            type(exc).__name__, exc))
        payload = {"mode": "apply" if args.apply else "dry_run",
                   "own_aging_count": 0, "takeover_eligible_count": 0,
                   "wedge_unanswered_count": 0,
                   "failed": ["lane_error: {}: {}".format(
                       type(exc).__name__, exc)]}
    json.dump(payload, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
