#!/usr/bin/env python3
"""Record on a Body's liveness carrier that its provider has refused it until a reset ().

A Body whose provider refuses its requests makes no tool call, so nothing ticks its carrier and
every door that judges the carrier (gates/body_hold.py) reads the live Body as dead once the
window passes. The refusal is the one moment the Body can say how long it will be silent: the
rejected request lands in the transcript as a synthetic assistant row whose ``quotaLimits`` names
the window's ``resetsAt`` (an epoch) with ``status: rejected``. stop-failure-hook.sh calls this
when a turn ends on an API error. It reads the transcript tail for that row, writes
``blocked_until`` / ``blocked_at`` / ``blocked_kind`` onto the Body's OWN carrier, leaves ``ts``
alone (a refreshed ``ts`` would claim a tick that never happened), and publishes the carrier
through the daemon the way the tick does for a worker Body. The Body's first tick after the wait
rewrites the carrier without the fields, which is how a Body that is working again clears them.

Nothing here decides anything. A row that is missing, old, not a rejection, or names a reset that
is not ahead leaves the carrier untouched, and every door judges it as it did before.

Reads the StopFailure payload on stdin for ``transcript_path``; without one it falls back to the
session's transcript under ``~/.claude/projects/<dashified-project-root>/<sid>.jsonl``.

Exit codes: 0 = recorded, 1 = nothing to record, 2 = error. The hook ignores all three.

Why, and the options rejected: core/config/rationale/body-provider-limit-block.md
"""
import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _dt import parse_naive_iso  # noqa: E402 -- guard-1398 SSOT, never raises
from _paths import PROJECT_ROOT, agent_state_dir  # noqa: E402
from gates.body_hold import (  # noqa: E402
    BLOCKED_AT, BLOCKED_KIND, BLOCKED_UNTIL, MAX_BLOCK_HOURS)

# The same measured tail as assistant-turn-freshness.py: the rejection is the last thing the
# turn wrote, so 400 KB holds it with orders of magnitude to spare and costs milliseconds.
TAIL_BYTES = 400_000
# A rejection older than this is history, not the failure that fired the hook.
RECENT_SECONDS = 600
# Clock skew between the harness's timestamp and this process's clock.
SKEW_SECONDS = 60
_KIND = re.compile(r"^[a-z0-9_]{1,32}$")


def _fmt(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S")


def _imposed_reset(row: dict, quota: dict, now: datetime):
    """(reset, kind) when this quota row imposes a wait that is still ahead, else None."""
    if quota.get("status") != "rejected":
        return None
    said = parse_naive_iso(row.get("timestamp"))
    if said is None or not -SKEW_SECONDS <= (now - said).total_seconds() <= RECENT_SECONDS:
        return None
    epoch = quota.get("resetsAt")
    if isinstance(epoch, bool) or not isinstance(epoch, (int, float)):
        return None
    try:
        reset = datetime.fromtimestamp(epoch).replace(microsecond=0)
    except (OverflowError, OSError, ValueError):
        return None
    if not now < reset <= now + timedelta(hours=MAX_BLOCK_HOURS):
        return None
    kind = quota.get("rateLimitType")
    return reset, (kind if isinstance(kind, str) and _KIND.match(kind) else "unknown")


def find_rejection(transcript, now: datetime):
    """(reset, kind) from the newest quota row in the transcript tail, or None.

    The newest row that speaks of the quota decides: a later row that is not a rejection
    means the Body got through again, and an older rejection is history. Scans the tail
    backwards, so the cost does not depend on the size of the transcript.
    """
    path = Path(transcript)
    size = path.stat().st_size
    n = min(TAIL_BYTES, size)
    with open(path, "rb") as f:
        if size > n:
            f.seek(size - n)
        chunk = f.read(n)
    lines = chunk.split(b"\n")
    if size > n:
        lines = lines[1:]              # a byte-offset seek lands mid-line: not a row
    for raw in reversed(lines):
        if b'"quotaLimits"' not in raw:
            continue
        try:
            row = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        quota = row.get("quotaLimits") if isinstance(row, dict) else None
        if isinstance(quota, dict):
            return _imposed_reset(row, quota, now)
    return None


def stamp_carrier(carrier: Path, sid: str, reset: datetime, kind: str, now: datetime) -> bool:
    """Write the block record onto the Body's own carrier. ``ts`` is left alone.

    False when the carrier is not this Body's (a carrier cannot be stamped on behalf of a
    session that did not write it). Per-process tmp name, as heartbeat-tick.sh uses, so two
    writers never share a pending file.
    """
    doc = json.loads(carrier.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or str(doc.get("sid") or "") != sid:
        return False
    doc[BLOCKED_UNTIL], doc[BLOCKED_AT], doc[BLOCKED_KIND] = _fmt(reset), _fmt(now), kind
    tmp = carrier.with_name(f"{carrier.name}.tmp.{os.getpid()}")
    try:
        tmp.write_text(json.dumps(doc) + "\n", encoding="utf-8")
        os.replace(tmp, carrier)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise
    return True


def publish(carrier: Path, agent: str, sid: str) -> str:
    """Push the carrier through the daemon, as heartbeat-tick.sh --body-only does.

    Both identity headers are sent: the endpoint admits exactly the caller's own carrier, and
    without them a worker box's push is refused. The hook has 5 s in all, so the call is
    bounded well below the client's 30 s default. Never raises.
    """
    os.environ.setdefault("RT_CURL_TIMEOUT", "3")
    try:
        import _rt
        reply = json.loads(_rt.rt_call(
            "POST", "/v1/admin/owncloud-sync-file", query={"path": str(carrier)},
            headers={"X-Mind-Agent": agent, "X-Mind-Sid": sid}))
    except Exception as exc:  # noqa: BLE001 -- delivery must never fail the hook
        return f"not published ({type(exc).__name__})"
    if not isinstance(reply, dict):
        return "not published (unexpected reply)"
    if reply.get("pushed"):
        return "published"
    return f"not pushed ({reply.get('reason') or reply.get('error') or 'no reason given'})"


def _default_transcript(sid: str) -> Path:
    # The convention aspirations-rejection-audit.py documents: `:` `/` `\` each become `-`.
    dashified = str(PROJECT_ROOT).replace("\\", "/").replace(":", "-").replace("/", "-")
    return Path(os.path.expanduser("~/.claude/projects")) / dashified / f"{sid}.jsonl"


def record(agent: str, sid: str, transcript, now: datetime):
    """(outcome, detail, reset_epoch). reset_epoch is the stamped reset as an int epoch, or
    None when nothing was stamped. The hook gates its standing-commitment release on this
    (g-306-708): a block further than the sequencer's place window away ends the session for
    good enough to give the kit back now; a shorter rate limit keeps it standing."""
    carrier = agent_state_dir(agent) / f"body-heartbeat-{sid}.json"
    if not carrier.is_file():
        return "no-carrier", "", None
    path = Path(transcript) if transcript else _default_transcript(sid)
    if not path.is_file():
        return "no-transcript", "", None
    found = find_rejection(path, now)
    if found is None:
        return "no-rejection", "", None
    reset, kind = found
    if not stamp_carrier(carrier, sid, reset, kind, now):
        return "carrier-not-its-own", "", None
    return "stamped", f"until={_fmt(reset)} kind={kind} {publish(carrier, agent, sid)}", int(reset.timestamp())


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--agent", required=True)
    parser.add_argument("--sid", required=True)
    parser.add_argument("--now", help="a naive stamp in the fleet's clock; the clock when omitted "
                                      "(a test seam)")
    args = parser.parse_args(argv)
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, UnicodeDecodeError):
        payload = {}
    transcript = payload.get("transcript_path") if isinstance(payload, dict) else None
    now = parse_naive_iso(args.now) if args.now else datetime.now().replace(microsecond=0)
    try:
        outcome, detail, reset_epoch = record(args.agent, args.sid, transcript, now)
    except Exception as exc:  # noqa: BLE001 -- a hook helper must not fail its caller
        print(f"body-block-stamp: error {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(f"body-block-stamp: {outcome} sid={args.sid[:8]} {detail}".rstrip())
    # Machine line for the hook (): the stamped reset the hook gates its
    # standing-commitment release on. stderr, so the stdout line above stays the human one.
    if outcome == "stamped" and reset_epoch is not None:
        kind = detail.split("kind=", 1)[1].split(" ", 1)[0]
        print(f"body-block-stamp: reset-epoch={reset_epoch} kind={kind}", file=sys.stderr)
    return 0 if outcome == "stamped" else 1


if __name__ == "__main__":
    sys.exit(main())
