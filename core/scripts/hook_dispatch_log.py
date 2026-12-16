#!/usr/bin/env python3
"""Reader for the hook dispatcher's anomaly log, core/logs/hook-dispatcher.jsonl.

hook_dispatch.py gives every child hook its own timeout. A child that outlives it is killed and the
call goes on WITHOUT that hook, so a gate that expires fails open. The dispatcher writes that down in
this log (`kind: timeout`) and nowhere else: the harness sees only the dispatcher's own slot finish,
so once a pair is installed the harness-side timeout counts fall to about zero whether or not children
still expire. Until this module nothing read the log (g-115-13874), which made the expiry rate of an
installed pair unobservable.

Readers:
  * the watchdog probe `hook-expiry` (agent-watchdog.py) reads only the bytes appended since its last
    tick, so no row falls between two ticks;
  * the command line below answers "what is this box's log saying" for a person or a Body;
  * the census under audit-reports/g-115-8878/scripts/ carries its OWN copy of the row reader and of
    `call_key`, because it is piped to a host as one file. Keep the row shape and the key in step with it.

The row shape is the writer's, hook_dispatch._note: {command, kind, detail, ts, event, sid, pid}, one JSON
object per line, `event` is `pre` or `post`, `ts` is the writer's local time, `pid` is the dispatcher
process (a row written before the writer stamped it has none). test_hook_dispatch_log.py drives the real
writer into this reader, so a changed writer reddens a test here.

ONE CALL, MANY ROWS. A call writes one row per hook that gave no verdict, so a count of rows is not a count
of calls. `call_key` names the call a row belongs to and `summarize` prints the two counts side by side
(guard-6807). Rows with a pid are keyed by it; rows without one keep the key every row had before it,
(ts, sid, event), in a bucket of their own, where a count can only be a minimum.

A ZERO MEANS NOTHING ON ITS OWN. The file only comes into being with the first anomaly, so "no rows"
is either a quiet dispatcher or one that never ran here. The verdict separates them with the
dispatcher's own per-event sentinel (core/logs/hook-fires/hook-dispatcher-pre|post, touched by the same
call that would have written a row): `quiet_dispatcher_live` is a counted zero, and
`blind_no_dispatcher_evidence` is no reading at all.

THE LAUNCH LEDGER. A row names a child that gave no verdict, so the rows have no denominator: how many children
started is in no row. The dispatcher also adds one byte per call to core/logs/hook-launches/<day>/<event>.<n>.<tool>,
n being the children that call started, so a file's size is a call count and `ls -l` of one day is the whole
table. `read_launches` and the report's `launches` read it. The dispatcher-side rate of "a gating hook outlived its
budget" is a day's `gating_timeouts_by_day` over that day's `launches.by_day.<day>.pre.children_started`: take
whole days, because the first day of a ledger starts part way through. `absent` is a dispatcher that predates the
ledger or never ran here, and no reading.

The ledger also holds two kinds of file that are not tool calls (g-393-34): `<Event>.1.<script>`, one byte per firing of
one of the nine session-level hook scripts (SessionStart, PreCompact x2, UserPromptSubmit x2, UserPromptExpansion, Stop x2,
StopFailure; written from bash by _hook_launch_count.sh), and `rule.1.<name>`, one byte per Read of `.claude/rules/<name>.md`
(hook_dispatch._rule_read). `launches.session_hooks.by_hook` and `launches.rule_reads.by_rule` list them with a total and a first
day each. A rule the harness loads into the context is not a Read, so an always-loaded rule has no count here by construction.

usage: hook_dispatch_log.py [--root DIR] [--since YYYY-MM-DD]
"""
import argparse
import json
import os
import re
import sys
import time

LOG_REL = ("core", "logs", "hook-dispatcher.jsonl")
LAUNCH_REL = ("core", "logs", "hook-launches")
SENTINEL_REL = ("core", "logs", "hook-fires")
SENTINEL_PREFIX = "hook-dispatcher-"
EVENTS = ("pre", "post")
# The other two kinds of ledger file. HOOK_EVENTS are the events of the session-level hook scripts (core/config/settings-hooks-required.json
# names them; test_hook_launch_count.py holds the two lists together) and RULE_CLASS heads a rule file's reads. EVENTS stays the two tool
# events: the census under audit-reports//scripts/ carries its own copy of them, and test_hook_dispatch_log.py pins the pair.
HOOK_EVENTS = ("SessionStart", "PreCompact", "UserPromptSubmit", "UserPromptExpansion", "Stop", "StopFailure")
RULE_CLASS = "rule"
# The two ways a row names its call (call_key). The first element of a call key is its bucket.
CALL_KEYS = ("pid", "no-pid")

# The dispatcher ran no registry hook for the call: every gate in the registry failed open at once.
WHOLE_REGISTRY = ("registry-unreadable", "internal-error", "stdin-no-eof")
# One child gave no verdict: it outlived its budget, or could not be started.
CHILD_NO_VERDICT = ("timeout", "spawn")

# A step of the tick reads at most this much, so a log that grew while nobody looked cannot stall it.
MAX_READ_BYTES = 8 * 1024 * 1024

_SCRIPT_RE = re.compile(r"([^\s/\\]+\.(?:sh|py|js|ps1|cmd|bat))\b")
# The launch ledger's names (hook_dispatch._count_launch): a day folder, and <event>.<children started>.<tool> inside it.
_DAY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_LAUNCH_NAME_RE = re.compile(r"(%s)\.([0-9]{1,4})\.([^.]{1,80})" % "|".join(EVENTS + HOOK_EVENTS + (RULE_CLASS,)))


def child_name(command):
    """The script a registry command runs, never the whole command line: `presence-tick.sh`."""
    text = str(command or "")
    found = _SCRIPT_RE.findall(text)
    if found:
        return found[0][:60]  # the first script-like token is the one run; later ones are its arguments
    head = text.split()[0] if text.split() else "unknown"
    return head.replace("\\", "/").rsplit("/", 1)[-1][:60] or "unknown"


def parse_lines(lines):
    """(rows, malformed). A row is a JSON object with a string `kind`. A torn line, and a line that is
    valid JSON but not an object (a lone `7` is one: rb-9779), count as malformed and never as a row."""
    rows, bad = [], 0
    for raw in lines:
        if not raw.strip():
            continue
        try:
            rec = json.loads(raw)
        except ValueError:
            bad += 1
            continue
        if isinstance(rec, dict) and isinstance(rec.get("kind"), str):
            rows.append(rec)
        else:
            bad += 1
    return rows, bad


def read_new(path, offset=0, max_bytes=MAX_READ_BYTES):
    """The rows appended after byte `offset`: (rows, malformed, new_offset, status).

    status: `ok`; `absent` (no file yet, which is a reading only beside a live sentinel); `rotated` (the
    file is shorter than `offset`, so it was replaced or truncated and is read from its start; a
    replacement that is already longer than `offset` is not seen); `unreadable` (it exists and cannot be
    read, and `offset` is returned unchanged so nothing is skipped).

    Only whole lines are consumed: a writer's partial last line waits for the next read.
    """
    try:
        size = os.path.getsize(path)
    except FileNotFoundError:
        return [], 0, 0, "absent"
    except OSError:
        return [], 0, offset, "unreadable"
    status = "ok"
    if offset > size:
        offset, status = 0, "rotated"
    try:
        with open(path, "rb") as fh:
            fh.seek(offset)
            chunk = fh.read(max_bytes)
    except OSError:
        return [], 0, offset, "unreadable"
    end = chunk.rfind(b"\n") + 1
    if end == 0 and len(chunk) >= max_bytes:  # one line longer than the cap: skip it, or the read never advances
        return [], 1, offset + len(chunk), status
    rows, bad = parse_lines(chunk[:end].splitlines())
    return rows, bad, offset + end, status


def read_all(path, max_bytes=MAX_READ_BYTES):
    """Every row in the file: (rows, malformed, status). read_new returns at most max_bytes a call, so a log
    that outgrew it is read in steps; the status is the first step's."""
    rows, bad, offset, first = [], 0, 0, None
    while True:
        got, skipped, nxt, status = read_new(path, offset, max_bytes)
        first = first or status
        rows += got
        bad += skipped
        if nxt <= offset or status in ("absent", "unreadable"):
            return rows, bad, first
        offset = nxt


def sentinels(root):
    """{event: last touch as epoch seconds, or None}: the dispatcher's own proof that it ran here."""
    out = {}
    for event in EVENTS:
        try:
            out[event] = os.path.getmtime(os.path.join(root, *SENTINEL_REL, SENTINEL_PREFIX + event))
        except OSError:
            out[event] = None
    return out


def read_launches(root, since=None):
    """The launch ledger (hook_dispatch._count_launch): how many calls started how many children, by day, event and
    tool. Counts only, read by stat: a file's size is its call count and its name carries the rest.

    `status` is `ok`, `absent` (no ledger directory: a dispatcher that predates it, or one that never ran here, which
    is no reading and not a count of zero) or `unreadable`. A file inside a day folder whose name is not the ledger's,
    and a day folder that cannot be listed, are counted in `unparsed` and never dropped; an entry beside the day
    folders that is not a day is not looked at. A call the harness killed before the dispatcher answered writes
    nothing, and two dispatchers appending in the same instant on Windows may lose a byte (inferred, not measured on
    a Windows host), so a count is a minimum by that much.

    Two more kinds of file share the day folders and are reported under keys of their own, so the tool-call tables read as they
    did: `session_hooks.by_hook["<Event>/<script>"]` (one byte per firing of a session-level hook script, written from bash by
    _hook_launch_count.sh) and `rule_reads.by_rule["<name>"]` (one byte per Read of `.claude/rules/<name>.md`, written by
    hook_dispatch._rule_read). A name carries `calls`, `first_day` and `by_day`, all inside the window `since` opens, and each
    section's `files` counts its own files: the top-level `files` and `unparsed` stay the tool-call files and the names no reader
    knows. A name that is absent is a zero only for the days its counter existed: a box that has not pulled the counter yet has no
    byte for it either, which is no reading, so read the other names' `first_day` beside an absent one."""
    base = os.path.join(root, *LAUNCH_REL)
    out = {"status": "ok", "days": [], "files": 0, "unparsed": 0, "by_day": {}, "by_event": {},
           "session_hooks": {"files": 0, "by_hook": {}}, "rule_reads": {"files": 0, "by_rule": {}}}
    try:
        days = sorted(d for d in os.listdir(base) if _DAY_RE.fullmatch(d) and (not since or d >= since))
    except FileNotFoundError:
        out["status"] = "absent"
        return out
    except OSError:
        out["status"] = "unreadable"
        return out
    found = []
    for day in days:
        try:
            names = os.listdir(os.path.join(base, day))
        except OSError:
            out["unparsed"] += 1
            continue
        out["days"].append(day)
        for name in names:
            m = _LAUNCH_NAME_RE.fullmatch(name)
            try:
                calls = os.path.getsize(os.path.join(base, day, name)) if m else None
            except OSError:
                calls = None
            if calls is None:
                out["unparsed"] += 1
            else:
                found.append((day, m.group(1), int(m.group(2)), m.group(3), calls))
    for day, event, n, tool, calls in sorted(found):
        if event not in EVENTS:  # a hook script's firings or a rule file's reads: one byte each, so `n` says nothing here
            if event == RULE_CLASS:
                section, table, key = out["rule_reads"], "by_rule", tool
            else:
                section, table, key = out["session_hooks"], "by_hook", "%s/%s" % (event, tool)
            section["files"] += 1
            per_name = section[table].setdefault(key, {"calls": 0, "first_day": day, "by_day": {}})  # sorted: the first file met is the first day
            per_name["calls"] += calls
            per_name["by_day"][day] = per_name["by_day"].get(day, 0) + calls
            continue
        out["files"] += 1
        started = calls * n
        per_event = out["by_event"].setdefault(event, {"calls": 0, "children_started": 0, "by_tool": {}})
        per_tool = per_event["by_tool"].setdefault(tool, {"calls": 0, "children_started": 0, "widths": {}})
        per_day = out["by_day"].setdefault(day, {}).setdefault(event, {"calls": 0, "children_started": 0})
        for bucket in (per_event, per_tool, per_day):
            bucket["calls"] += calls
            bucket["children_started"] += started
        per_tool["widths"][str(n)] = per_tool["widths"].get(str(n), 0) + calls
    return out


def _atom(value):
    """A JSON value as part of a key: a scalar as it is, an array or an object by its text. A row may carry any
    JSON in a field (parse_lines asks only for an object with a string kind), and a key that cannot be hashed
    would make the whole count raise, taking down every real expiry counted in the same call."""
    return value if value is None or isinstance(value, (str, int, float, bool)) else json.dumps(value, sort_keys=True)


def call_key(row):
    """What names the call a row belongs to. The first element is the bucket (CALL_KEYS).

    The rows of one call share the dispatcher's pid, so a row with a pid is keyed (pid, ts, event, sid): two
    calls of one session inside the same second differ by pid, and a pid reused later differs by ts. A pid is
    never the key alone. A row without a usable pid (written before the writer stamped it, or a pid that is
    not an integer) is keyed (ts, sid, event) as every row was, in a bucket of its own, so it can neither
    join a pid-keyed call nor fall out of the counts (rb-6685).

    Two residuals of the pid key: a pid reused inside one second reads as one call, and the writer stamps `ts`
    row by row, so a call whose rows straddle a second boundary reads as two."""
    pid = row.get("pid")
    ts, event, sid = _atom(row.get("ts")), _atom(row.get("event")), _atom(row.get("sid"))
    if isinstance(pid, int) and not isinstance(pid, bool):
        return ("pid", pid, ts, event, sid)
    return ("no-pid", ts, sid, event)


def _count(items):
    out = {}
    for item in items:
        out[item] = out.get(item, 0) + 1
    return dict(sorted(out.items()))


def summarize(rows):
    """Counts only: kinds, days, which child scripts expired on a gating (pre) event, and how many calls
    lost a hook. A call is counted once however many rows it wrote, and `rows` is printed beside
    `calls_that_wrote_a_row` for that reason (guard-6807). `keyed_by` splits both counts by the key that
    named the call (call_key): a call whose rows carry a pid is counted as a call, a call whose rows do not
    only as a minimum, two calls of one session inside the same second reading as one."""
    stamps = sorted(str(r.get("ts")) for r in rows if r.get("ts"))
    keys = [call_key(r) for r in rows]
    losing = [r for r in rows if r["kind"] in WHOLE_REGISTRY + CHILD_NO_VERDICT]
    gating = [r for r in rows if r.get("event") == "pre"]
    return {
        "rows": len(rows),
        "calls_that_wrote_a_row": len(set(keys)),
        "keyed_by": {bucket: {"rows": sum(1 for k in keys if k[0] == bucket),
                              "calls": len({k for k in keys if k[0] == bucket})} for bucket in CALL_KEYS},
        "first_ts": stamps[0] if stamps else None,
        "last_ts": stamps[-1] if stamps else None,
        "by_kind": _count(r["kind"] for r in rows),
        "by_event_kind": {ev: _count(r["kind"] for r in rows if r.get("event") == ev) for ev in EVENTS},
        "by_day_rows": _count(str(r.get("ts"))[:10] for r in rows if r.get("ts")),
        "gating_children_expired": _count(child_name(r.get("command")) for r in gating if r["kind"] == "timeout"),
        "gating_children_not_started": _count(child_name(r.get("command")) for r in gating if r["kind"] == "spawn"),
        "gating_timeouts_by_day": _count(str(r["ts"])[:10] for r in gating if r["kind"] == "timeout" and r.get("ts")),
        "whole_registry_skipped": sum(1 for r in rows if r["kind"] in WHOLE_REGISTRY),
        "calls_that_lost_a_hook": len({call_key(r) for r in losing}),
        "calls_that_lost_a_gating_hook": len({call_key(r) for r in losing if r.get("event") == "pre"}),
    }


def verdict(status, row_count, sentinel_times):
    if status == "unreadable":
        return "log_unreadable"
    if row_count:
        return "rows"
    if any(sentinel_times.values()):
        return "quiet_dispatcher_live"
    return "blind_no_dispatcher_evidence"


def report(root, since=None):
    """The whole answer for one checkout: the verdict with its reason token, the log's first and last
    row beside the count (a count means nothing without the window it covers: guard-1477), and the
    sentinel times as ISO strings."""
    path = os.path.join(root, *LOG_REL)
    rows, bad, status = read_all(path)
    if since:
        rows = [r for r in rows if str(r.get("ts", ""))[:10] >= since]
    marks = sentinels(root)
    iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t)) if t else None  # noqa: E731
    return {
        "root": root,
        "log": {"path": "/".join(LOG_REL), "status": status, "malformed_lines": bad,
                "bytes": os.path.getsize(path) if status in ("ok", "rotated") else 0},
        "sentinels": {ev: iso(t) for ev, t in marks.items()},
        "since": since,
        "verdict": verdict(status, len(rows), marks),
        "summary": summarize(rows),
        "launches": read_launches(root, since),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="Read this checkout's hook dispatcher anomaly log.")
    ap.add_argument("--root", default=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                    help="checkout root (default: the one this script is in)")
    ap.add_argument("--since", default=None, help="count only rows from this day on, YYYY-MM-DD")
    args = ap.parse_args(argv)
    print(json.dumps(report(args.root, args.since), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
