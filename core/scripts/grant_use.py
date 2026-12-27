#!/usr/bin/env python3
"""Grant-use receipts: tie an executed action to the standing grant that licensed it.

A standing grant (the `## Standing User Grants` table of the world's
capability-routing convention, ids `grant-NNN`) licenses an action once. Until this
module nothing recorded WHEN the fleet then acted under one, so the owner learned
what was done from the counterparty and not from the fleet. This module is the
ledger and its two readers.

  <world>/grant-use.jsonl     one row per (grant id, executed action), append-only
  row: ts, grant_id, action, target, goal_id, writer, agent, session_id,
       grant_resolved (true / false / null = table unreadable), note

WRITERS. Each calls record(); the in-process ones go through record_citations(),
which fails OPEN (guard-142): a ledger error never changes the verdict it wraps.

  manual                    `grant-use.sh record ...` - any skill or agent citing a grant
  capability-gate           gates/capability.py - an override whose justification names a grant
  audit-user-to-agent-drop  `audit-user-to-agent.py --record-drop` - the user leg of a goal
                            was dropped under a grant (verified against the store first)

COVERAGE, STATED WHERE THE READER LOOKS (guard-6129). The ledger is a floor and
never a census: an action taken under a grant by a path that does not record is
absent from it, so an empty report means "no recording writer fired" and not "no
action was taken under a grant". format_report() prints that sentence every time.

A grant id that is not in the table is still recorded, flagged `grant_resolved:
false`, because a citation that dangles is itself a finding (guard-6632). When the
table cannot be read at all the flag is null, never false: an unreadable table must
not make every citation look dangling.

TEST SANDBOXES (g-370-12609). A test that runs a script which records can reach the
real grant-use.sh in spite of its own PATH stub: a BASH_ENV file that prepends
core/scripts does that to every child bash. So record() refuses a call that names no
world when it runs from a temp directory and the ledger is not itself a temp one.

Row shape is NOT the shape of world/audit-user-to-agent.jsonl, which records the
PROMOTE lane's routing change per goal and no executed action.

RETIRING A WRONG ROW. A row is never edited or deleted: the ledger is a line-union
store (coordination_merge), so a deleted line comes back from any box that still holds
it (guard-1072). `retire` appends a marker line naming the row's ts and grant id, and
read_uses() hides every row a marker names, wherever the marker sits in the file (a
union merge does not keep line order). The original line stays as the audit trail.
read_uses() is the only reader; nothing else parses the file.
"""

import argparse
import datetime as _dt
import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _stdio import reconfigure_stdio  # type: ignore  # noqa: E402

LEDGER_NAME = "grant-use.jsonl"
WRITERS = ("manual", "capability-gate", "audit-user-to-agent-drop")
RETIRE_OP = "retire"

# A grant id as it appears in prose: `grant-014`, never the tail of a longer token.
GRANT_ID_RE = re.compile(r"(?<![\w-])grant-\d+(?![\w-])")
_TABLE_ROW = re.compile(r"^\|\s*(grant-\d+)\s*\|(.+)$")
_TS_FMT = "%Y-%m-%dT%H:%M:%S"

COVERAGE_NOTE = (
    "Recorded only by: grant-use.sh record (the ship-product-pr merge step runs it; any "
    "other skill or agent may), a capability-gate override that names a grant, and "
    "audit-user-to-agent.py --record-drop. An action taken under a grant by any other "
    "path, or narrated only in a goal's closure note or a board post, is not listed, so "
    "this is a floor and never a census."
)


def _clip(value, limit):
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _default_world_dir():
    try:
        from _paths import WORLD_DIR  # type: ignore
    except Exception:
        return None
    return Path(WORLD_DIR) if WORLD_DIR else None


def _resolve_world(world_dir):
    return Path(world_dir) if world_dir else _default_world_dir()


def ledger_path(world_dir=None):
    world = _resolve_world(world_dir)
    return world / LEDGER_NAME if world else None


def _temp_roots():
    return (tempfile.gettempdir(), "/tmp", "/var/tmp")


def _in_temp(path):
    """True when `path` is, or sits inside, a system temp directory."""
    real = os.path.normcase(os.path.realpath(str(path)))
    for root in _temp_roots():
        root = os.path.normcase(os.path.realpath(root))
        if real == root or real.startswith(root + os.sep):
            return True
    return False


# A cell ends at the first pipe that is neither escaped nor inside a code span.
_CELL = re.compile(r"(?:\\.|`[^`]*`|[^|])*")


def grant_rows(world_dir=None):
    """{grant id: full scope cell, unclipped} from the standing-grants table, or
    None if unreadable. Same None-versus-{} contract as grant_heads, which reads
    through this. felt-sense-ownership.py --grants matches blocked goals against it.
    """
    world = _resolve_world(world_dir)
    if world is None:
        return None
    path = world / "conventions" / "capability-routing.md"
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    rows = {}
    in_section = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("## "):
            in_section = stripped.lower().startswith("## standing user grants")
            continue
        if not in_section:
            continue
        m = _TABLE_ROW.match(stripped)
        if m:
            rows[m.group(1)] = _CELL.match(m.group(2)).group(0).replace("\\|", "|")
    return rows


def grant_heads(world_dir=None):
    """{grant id: scope head} from the standing-grants table, or None if unreadable.

    None and {} differ on purpose: None = the table could not be read (no verdict
    on any citation), {} = the table was read and holds no grant rows.
    """
    rows = grant_rows(world_dir)
    if rows is None:
        return None
    return {gid: _clip(cell.replace("**", "").strip(), 90) for gid, cell in rows.items()}


def record(grant_id, action, target, *, goal_id=None, writer="manual", note=None,
           agent=None, session_id=None, world_dir=None):
    """Append one receipt row and return it. Raises ValueError on a malformed
    request or a test-sandbox write (see the module docstring) and OSError (or the
    backend's error) when the append fails."""
    if not GRANT_ID_RE.fullmatch(str(grant_id or "")):
        raise ValueError(f"grant id must look like grant-014, got {grant_id!r}")
    if not str(action or "").strip() or not str(target or "").strip():
        raise ValueError("action and target are both required")
    if writer not in WRITERS:
        raise ValueError(f"writer must be one of {WRITERS}, got {writer!r}")
    path = ledger_path(world_dir)
    if path is None:
        raise OSError("no world directory resolved (set WORLD_PATH or pass world_dir)")
    if world_dir is None and _in_temp(os.getcwd()) and not _in_temp(path):
        raise ValueError(f"will not write {path} from a temp directory, which is where a "
                         "test sandbox runs; a test passes --world-dir, a real use runs "
                         "from the repo")
    heads = grant_heads(world_dir)
    row = {
        "ts": _dt.datetime.now().strftime(_TS_FMT),
        "grant_id": grant_id,
        "action": _clip(action, 200),
        "target": _clip(target, 200),
        "goal_id": goal_id or None,
        "writer": writer,
        "agent": agent or os.environ.get("MIND_AGENT") or None,
        "session_id": session_id or os.environ.get("MIND_SID") or None,
        "grant_resolved": None if heads is None else grant_id in heads,
    }
    if note:
        row["note"] = _clip(note, 400)
    from _fileops import locked_append_jsonl  # type: ignore
    locked_append_jsonl(str(path), row)
    return row


def record_citations(text, *, action, target, goal_id=None, writer, note=None,
                     agent=None, world_dir=None):
    """Record one row per distinct grant id named in `text`. FAIL-OPEN: never raises,
    returns the rows that landed, and says why on stderr when one did not."""
    written = []
    try:
        ids = sorted(set(GRANT_ID_RE.findall(text or "")))
    except Exception:
        return written
    for gid in ids:
        try:
            written.append(record(gid, action, target, goal_id=goal_id, writer=writer,
                                  note=note, agent=agent, world_dir=world_dir))
        except Exception as exc:  # a receipt must never block the action it receipts
            print(f"[grant-use] WARN: receipt for {gid} not written: {exc}", file=sys.stderr)
    return written


def retire(grant_id, row_ts, reason, *, agent=None, session_id=None, world_dir=None):
    """Append a marker that hides every live row of `grant_id` stamped `row_ts`, and
    return it. Raises ValueError when the request is malformed or no live row matches
    (so retiring the same row twice refuses) and OSError when the append fails."""
    if not GRANT_ID_RE.fullmatch(str(grant_id or "")):
        raise ValueError(f"grant id must look like grant-014, got {grant_id!r}")
    if not str(reason or "").strip():
        raise ValueError("a reason is required")
    path = ledger_path(world_dir)
    if path is None:
        raise OSError("no world directory resolved (set WORLD_PATH or pass world_dir)")
    live = [r for r in read_uses(world_dir) if r["ts"] == row_ts and r["grant_id"] == grant_id]
    if not live:
        raise ValueError(f"no live receipt row for {grant_id} at {row_ts}")
    marker = {
        "ts": _dt.datetime.now().strftime(_TS_FMT),
        "op": RETIRE_OP,
        "retires_grant": grant_id,
        "retires_ts": row_ts,
        "retired_rows": len(live),
        "reason": _clip(reason, 400),
        "agent": agent or os.environ.get("MIND_AGENT") or None,
        "session_id": session_id or os.environ.get("MIND_SID") or None,
    }
    from _fileops import locked_append_jsonl  # type: ignore
    locked_append_jsonl(str(path), marker)
    return marker


def read_uses(world_dir=None, since=None):
    """Live rows with ts >= since (ISO date or datetime; None = all), oldest first.

    A row a `retire` marker names is not live, wherever the marker sits. Unparseable
    lines are skipped, not fatal: a reader of an append-only ledger must survive one
    torn line."""
    path = ledger_path(world_dir)
    if path is None or not path.is_file():
        return []
    rows, retired = [], set()
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if row.get("op") == RETIRE_OP:
            retired.add((row.get("retires_ts"), row.get("retires_grant")))
        elif row.get("grant_id") and row.get("ts"):
            rows.append(row)
    rows = [r for r in rows if (r["ts"], r["grant_id"]) not in retired]
    if since:
        rows = [r for r in rows if r["ts"] >= since]
    return sorted(rows, key=lambda r: r["ts"])


def none_recorded_line(since=None):
    """The one sentence every reader prints when a window holds no live row. The
    on-disk report and the emailed digest both call it, so the wording cannot split."""
    return f"none recorded ({f'since {since}' if since else 'lifetime'})."


def format_report(rows, *, since=None, heads=None):
    """The 'Grant uses since last report' section, grouped by grant id."""
    window = f"since {since}" if since else "lifetime"
    lines = ["## Grant uses since last report"]
    if not rows:
        lines.append(none_recorded_line(since))
        lines.append(COVERAGE_NOTE)
        return "\n".join(lines) + "\n"
    by_grant = {}
    for r in rows:
        by_grant.setdefault(r["grant_id"], []).append(r)
    lines.append(f"{len(rows)} use(s) across {len(by_grant)} grant(s), {window}.")
    for gid in sorted(by_grant):
        group = by_grant[gid]
        head = (heads or {}).get(gid)
        label = f" - {head}" if head else (
            "" if heads is None else " - NOT IN THE STANDING-GRANT TABLE")
        lines.append(f"{gid}{label} ({len(group)})")
        for r in group:
            goal = f" [{r['goal_id']}]" if r.get("goal_id") else ""
            who = r.get("agent") or "?"
            lines.append(f"  {r['ts']}  {r.get('action', '?')}  ->  "
                         f"{r.get('target', '?')}{goal}  ({r.get('writer', '?')}, {who})")
    lines.append(COVERAGE_NOTE)
    return "\n".join(lines) + "\n"


def _cmd_record(args):
    try:
        row = record(args.grant, args.action, args.target, goal_id=args.goal,
                     writer="manual", note=args.note, world_dir=args.world_dir)
    except ValueError as exc:
        print(f"[grant-use] refused: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"[grant-use] FAILED to write the receipt: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(row, ensure_ascii=True))
    if row["grant_resolved"] is False:
        print(f"[grant-use] WARN: {args.grant} is not in the standing-grant table; "
              "recorded anyway, flagged grant_resolved=false.", file=sys.stderr)
    return 0


def _cmd_report(args):
    rows = read_uses(args.world_dir, args.since)
    sys.stdout.write(format_report(rows, since=args.since,
                                   heads=grant_heads(args.world_dir)))
    return 0


def _cmd_retire(args):
    try:
        marker = retire(args.grant, args.ts, args.reason, world_dir=args.world_dir)
    except ValueError as exc:
        print(f"[grant-use] refused: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"[grant-use] FAILED to write the marker: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(marker, ensure_ascii=True))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Standing-grant use receipts.")
    ap.add_argument("--world-dir", default=None, help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd", required=True)
    rec = sub.add_parser("record", help="receipt one action taken under a grant")
    rec.add_argument("--grant", required=True, help="grant id, e.g. grant-014")
    rec.add_argument("--action", required=True, help="what was done, one line")
    rec.add_argument("--target", required=True, help="what it was done to")
    rec.add_argument("--goal", default=None, help="goal id the action served")
    rec.add_argument("--note", default=None)
    rep = sub.add_parser("report", help="list receipts, grouped by grant id")
    rep.add_argument("--since", default=None, help="ISO date or datetime; omit for all")
    ret = sub.add_parser("retire", help="hide a wrong row (appends a marker; the row stays as the audit trail)")
    ret.add_argument("--grant", required=True, help="grant id of the wrong row, e.g. grant-014")
    ret.add_argument("--ts", required=True, help="the wrong row's ts, exactly as `report` prints it")
    ret.add_argument("--reason", required=True, help="why the row is wrong")
    args = ap.parse_args(argv)
    return {"record": _cmd_record, "report": _cmd_report, "retire": _cmd_retire}[args.cmd](args)


if __name__ == "__main__":
    reconfigure_stdio()
    sys.exit(main())
