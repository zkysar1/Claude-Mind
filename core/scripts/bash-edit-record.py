#!/usr/bin/env python3
"""bash-edit-record.py -- the body of bash-edit-record.sh: log the neutral framework files a Bash call changed ( u12).

The wrapper resolves the agent and the cursor window in bash, then starts this ONCE per Bash call. Before u12 the wrapper started two
interpreters (one only to read the session id and hash the command, the second for the work below) and the second parsed the tail of the
edit log before it knew whether there was anything to compare with it.

Environment from the wrapper:
  LOGP  the agent's uncommitted-edits.jsonl          CUR / NOWE  the cursor and the current time, whole epoch seconds
  PROOT the project root                              SID         the session id (anything outside [A-Za-z0-9_-] is dropped)
  SDIR  core/scripts (for _bash_inflight, _edit_record_skip)      SROOT  the agent's sessions/ directory
  KEYSRC=stdin  the window key is derived here from the hook payload on stdin (the wrapper read the session id from the payload's
                first key); otherwise KEY holds it, as the wrapper's own fallback interpreter printed it. The key can be '' (no window).

Fail-open (guard-141): anything that goes wrong here is the wrapper's `|| true`; nothing this file does may block the command.
"""
import json
import os
import sys
import time

# A session id is a uuid; anything else is dropped rather than written.
_SID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
sid = os.environ.get("SID", "").strip()  # a Windows python may leave a trailing \r
if not all(c in _SID_CHARS for c in sid):
    sid = ""
proot = os.environ["PROOT"]
logp = os.environ["LOGP"]
cur = int(os.environ["CUR"])
nowe = int(os.environ["NOWE"])

sys.path.insert(0, os.environ.get("SDIR", ""))


def _key_from_payload():
    """The window key of the command in the payload on stdin; '' when the payload or the command cannot be read."""
    try:
        from _bash_inflight import command_key
        d = json.load(sys.stdin)
        return command_key((d.get("tool_input") or {}).get("command") or "")
    except Exception:
        return ""


# Close this command's window first so its start counts below; every window
# still open is a command some session of this agent is running right now.
# Without the module nothing is credited to anyone (sid ""), never the old
# first-to-finish stamp: a missing record is listed at commit, a wrong one ships.
try:
    import _bash_inflight
    attribute = _bash_inflight.attribute
    sroot = os.environ.get("SROOT", "").strip()
    key = (_key_from_payload() if os.environ.get("KEYSRC") == "stdin" else os.environ.get("KEY", "")).strip()
    own_start = (_bash_inflight.close_window(os.path.join(sroot, sid), key)
                 if sroot and sid and key else None)
    windows = _bash_inflight.open_windows(sroot) if sroot else []
    if own_start is not None:
        windows.append((sid, own_start))
except Exception:
    windows = []

    def attribute(mtime, windows):
        return "", []

# Without the module the walk skips only the names it skipped before the list
# existed: extra rows are noise, a dropped edit is not.
try:
    from _edit_record_skip import skip_dir
except Exception:
    def skip_dir(rel_dir, name):
        return name in (".git", ".python-shim", "__pycache__", "node_modules", ".pytest_cache")

scan_roots = [os.path.join(proot, "core"), os.path.join(proot, ".claude")]

# Dedup on (file, mtime) against what is already logged (the Write/Edit
# recorder + prior runs). A change already recorded, by its writer's own
# recorder, keeps that record's sid.
#
# Only the last TAIL_BYTES of the log are read (, guard-875). A candidate
# has mtime > cursor, so its writer's row was appended after the cursor was last
# advanced and sits among the last rows. The log has no bound of its own (157,602
# rows and 26.9 MB on one box: 0.3 s of json.loads on every Bash call). A row older
# than the window is not seen, and its change is recorded a second time: a duplicate,
# never a loss. The row the window cuts through is not valid JSON and is skipped
# like any other.
#
# The tail is read on the FIRST candidate and not before (u12): it is only ever compared
# with a candidate, and almost every Bash call changes no framework file, so the 6,000 rows
# of json.loads (19 ms on a loaded box, 861 KB of log) were parsed to compare with nothing.
TAIL_BYTES = 1 << 20


def _logged_rows():
    seen = set()
    try:
        with open(logp, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - TAIL_BYTES))
            tail = f.read().decode("utf-8", "replace")
        for line in tail.split("\n"):
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
                seen.add((str(e.get("file") or "").replace("\\", "/"), int(e.get("mtime"))))
            except Exception:
                pass
    except FileNotFoundError:
        pass
    except Exception:
        pass
    return seen


seen = None
now_iso = time.strftime("%Y-%m-%dT%H:%M:%S")
new_entries = []
for root in scan_roots:
    if not os.path.isdir(root):
        continue
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(dirpath, proot).replace("\\", "/")
        dirnames[:] = [d for d in dirnames if not skip_dir(rel_dir, d)]
        for fn in filenames:
            fp = os.path.join(dirpath, fn)
            try:
                m = int(os.path.getmtime(fp))
            except Exception:
                continue
            # (cursor, now]; +2s slack absorbs same-second clock granularity.
            if m <= cur or m > nowe + 2:
                continue
            rel = os.path.relpath(fp, proot).replace("\\", "/")
            if seen is None:
                seen = _logged_rows()
            if (rel, m) in seen:
                continue
            seen.add((rel, m))
            rec_sid, cands = attribute(m, windows)
            entry = {"file": rel, "mtime": m, "edit_ts": now_iso, "goal_id": "", "sid": rec_sid}
            if cands:
                entry["candidates"] = cands
            new_entries.append(entry)

if new_entries:
    try:
        with open(logp, "a", encoding="utf-8") as f:
            for e in new_entries:
                f.write(json.dumps(e, separators=(",", ":")) + "\n")
    except Exception:
        pass
