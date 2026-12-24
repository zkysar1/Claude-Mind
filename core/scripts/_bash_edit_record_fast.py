#!/usr/bin/env python3
# IRREDUCIBLY LOCAL -- per-tool-call hook hot path: the dispatcher imports this under python -S. Standard library only;
# never import _paths here (it needs yaml and writes a warning when no agent is bound), never add a remote hop.
"""The Bash edit recorder, worked out in the dispatcher's own process and held against its child (hook_inprocess.py; ).

bash-edit-record.sh runs after every Bash call and prints nothing: what it does is on disk. This module reads what the launcher reads
and works out the rows it would append, with the read half of the engine (_bash_edit_record.find_rows), so the rules of the scan are
written once.

WHICH CALLS. A payload whose first key is a plain session id and whose command can be read, from a dispatcher whose environment names no
agent, session or path (HOOK_PATHS_FROM_FILES, as for _context_reads_fast.py), a session with exactly one flat binding, a cursor that
holds plain digits, and no scan a daemon still owes (.bash-edit-pending). Every other call is the child's: a first run, a cursor that
cannot be read, no binding or two, a daemon that ended with a scan queued (g-378-19178).

WHAT COMMIT LEAVES: what the launcher leaves, with the cursor written last: the rows, the window of the command closed, the cursor.
The dispatcher abandons a commit at its deadline and starts no child after it, so one stopped on the way leaves the cursor, and the next
call scans the window again. A row a call beside this one logged since the walk is not appended again, nor one the Write/Edit recorder of
another agent logged, and the window is closed only while it is the one that was there before the walk.

THE COMPARED CALL. Every call of every session of the agent shares one cursor and one log, and calls run side by side: one may log what
another found, move the cursor between the answer and the child, or append rows of its own. So "unlike" allows for nothing by number
(rb-103072) and names a difference only where no call beside this one can have made it:
  - a file found here with no row in the log: only where the file has not moved since and no other window is or was open;
  - a row stamped otherwise: only where no window that could have counted for that change has opened or closed, and the row names no
    session whose window was seen at neither read (it ran wholly between them);
  - a row of the recorder for a file not found here: only where the file keeps that time before and after the same walk against an empty
    log, and that walk does not name it either (a listing of Windows can lag behind a file a writer holds open, rb-103079). The walk is
    asked again only while the compare has time for it: one that overran would be tallied as a mismatch;
  - a cursor older than this call's clock: only where no other window is or was open;
  - the window of this command still open: only where no other window is or was open.
A log rewritten beside the call (a prune, a commit) and a scan the daemon still has to run are not compared, and neither is a file or a
row of a change that the log or windows of another agent say otherwise about than they did to the walk (g-378-17490). Whatever cannot be
shown either way is None (unpaired).
"""
import json
import os
import time

# hook_dispatch.py (PATH_ENV_NAMES) sets this for its children when nothing in ITS environment names an agent, a session or a path.
PATHS_FROM_FILES = "HOOK_PATHS_FROM_FILES"
# The files of the launcher and of the daemon's handler, in the agent's session/ folder.
LOG = "uncommitted-edits.jsonl"
CURSOR = ".bash-edit-cursor"
PENDING = ".bash-edit-pending"   # hooks_eval.py replies before it scans, and this file is there while a scan of its waits
MARK_BYTES = 256                 # the end of the log as the answer saw it: a rewrite of the log moves these bytes
ADDED_MAX = 1 << 20              # more appended during one call than the engine reads back (TAIL_BYTES) is not compared
PENDING_WAIT_S = 1.0             # the compare has hook_inprocess.DEADLINE_S in all, and its second walk must fit beside this wait


def _cursor(path):
    """The epoch in the cursor file as the launcher reads it ($(<file) drops the newlines at its end), or None where it is no plain number."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read(64)
    except OSError:
        return None
    text = raw.rstrip(b"\n")
    return int(text) if len(raw) < 64 and text.isdigit() else None


def _end_of(logp):
    """(size, last bytes) of the log, (0, b"") where there is none."""
    try:
        with open(logp, "rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            fh.seek(max(0, size - MARK_BYTES))
            return size, fh.read(min(size, MARK_BYTES))
    except FileNotFoundError:
        return 0, b""


def _added(logp, size, mark):
    """The rows appended past "size", or None where the log no longer ends there as it did."""
    try:
        with open(logp, "rb") as fh:
            fh.seek(size - len(mark))
            if fh.read(len(mark)) != mark:
                return None
            data = fh.read(ADDED_MAX + 1)
    except FileNotFoundError:
        return [] if size == 0 else None
    if len(data) > ADDED_MAX:
        return None
    rows = []
    for line in data.split(b"\n"):
        try:
            row = json.loads(line)
        except ValueError:
            continue             # a blank line, or one a writer has not finished
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _scanned(pending):
    """True once no scan of the daemon waits: it names the oldest unscanned window in this file before it replies and removes the file once
    its queue is empty."""
    deadline = time.monotonic() + PENDING_WAIT_S
    while os.path.exists(pending):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)
    return True


def _mtime(project_dir, rel):
    try:
        return int(os.stat(os.path.join(project_dir, rel)).st_mtime)
    except (OSError, TypeError, ValueError):
        return None


def _others(inflight, sroot, sid, own):
    """The open windows of the agent's sessions, without the one of this command."""
    return set(inflight.open_windows(sroot)) - {(sid, own)}


def _stamp(row):
    return row.get("sid"), tuple(row.get("candidates") or ())


def _named(stamp):
    """The sessions a stamp names."""
    return {sid for sid in (stamp[0],) + stamp[1] if sid}


def record(payload, project_dir, env):
    if env.get(PATHS_FROM_FILES) != "1" or env.get("MIND_AGENT"):
        return None
    try:
        import _bash_edit_record as engine
        import _bash_inflight as inflight
        import _bash_inject_fast as fast
        from _retrieval_pulse_fast import _agent, _session

        if fast._esc is None:            # a python built without the C modules it stands on
            return None
        sid = _session(payload)
        if sid is None:
            return None
        found = _agent(fast, project_dir, sid)
        if found is None:
            return None
        key = engine.payload_key(json.loads(payload))
        state = os.path.join(found[1], fast._SESSION_DIRNAME)
        sroot = os.path.join(found[1], fast._SESSIONS_DIRNAME)
        pending = os.path.join(state, PENDING)
        if os.path.exists(pending):      # a scan a daemon still owes, of an older window where it ended with one queued
            return None
        cursor, logp = os.path.join(state, CURSOR), os.path.join(state, LOG)
        cur = _cursor(cursor)
        if cur is None:
            return None
        nowe = int(time.time())
        # The windows before the log, as the engine reads them: a call writes its rows and then closes its window, so one that ends
        # between the two reads is among the windows, or its rows are before the mark.
        own = inflight.window_start(os.path.join(sroot, sid), key) if key else None
        others = _others(inflight, sroot, sid, own)
        size, mark = _end_of(logp)       # before the walk: a row appended during it is among the added ones
        began = time.monotonic()
        walked = []                      # what the walk read of the other agents; empty where it found no change to ask them about
        rows = engine.find_rows(proot=project_dir, logp=logp, cur=cur, nowe=nowe, sid=sid, sroot=sroot, key=key, knowledge=walked)
        walk_s = time.monotonic() - began
    except Exception:  # noqa: BLE001 -- whatever cannot be read plainly is the child's
        return None

    def commit():
        fresh = rows
        if rows:                         # the launcher scans after it moves the cursor: a row logged since the walk is left alone
            logged = engine._logged_rows(logp) | engine._other_agents(logp, sroot, inflight.open_windows)[0]
            fresh = [row for row in rows if (row["file"], row["mtime"]) not in logged]
        engine.write_rows(logp, fresh, sid=sid, sroot=sroot, key=key, started=own)
        try:                             # last: a commit abandoned at the deadline before here leaves this window to the next call
            with open(cursor, "wb") as fh:
                fh.write(b"%d\n" % nowe)
        except OSError:
            pass                         # the launcher goes on too

    def unlike(child):
        """The files the child left otherwise than commit would have, "", or None where the calls beside it moved what both read."""
        began = time.monotonic()
        if not _scanned(pending):
            return None
        now_open = _others(inflight, sroot, sid, own)     # before the log, for the reason record() gives
        added = _added(logp, size, mark)
        if added is None:
            return None
        seen_open = {sid} | {session for session, _ in others | now_open}
        differs, beside = set(), False
        asked = []                       # what the other agents know now: read once, and only when a difference is about to be named

        def moved(at):
            if not asked:
                asked.append(engine._other_agents(logp, sroot, inflight.open_windows))
            (edited, running), (edited_now, running_now) = walked[0], asked[0]
            return (at in edited) != (at in edited_now) or running(at) != running_now(at)

        logged = {}                      # (file, mtime) -> the recorder's stamps; the Write/Edit recorder marks its own rows "rec"
        for row in added:
            stamps = logged.setdefault((row.get("file"), row.get("mtime")), [])
            if "rec" not in row:
                stamps.append(_stamp(row))
        for row in rows:
            at = row["file"], row["mtime"]
            stamps = logged.pop(at, None)
            if stamps is None:           # found here, and no row for it
                if others or now_open or _mtime(project_dir, at[0]) != at[1] or moved(at):
                    beside = True
                else:
                    differs.add(LOG)
            elif _stamp(row) not in stamps:
                if (not stamps or any(_named(stamp) - seen_open for stamp in stamps)
                        or any(int(start) <= at[1] for _, start in others ^ now_open) or moved(at)):
                    beside = True
                else:
                    differs.add(LOG)
        # What is left was logged and not found here (a row older than the cursor is of a call that read an older one).
        unfound = [at for at, stamps in logged.items() if stamps and isinstance(at[1], int) and at[1] >= cur]
        if unfound:
            from hook_inprocess import DEADLINE_S        # what the whole compare has
            if time.monotonic() - began + 2 * walk_s >= DEADLINE_S:
                beside = True            # no time left to ask the walk again
            else:
                before = [_mtime(project_dir, at[0]) for at in unfound]
                again = engine.find_rows(proot=project_dir, logp="", cur=cur, nowe=int(time.time()), sid=sid, sroot=sroot, key=key)
                named = {(row["file"], row["mtime"]) for row in again}
                for at, first in zip(unfound, before):
                    if first == at[1] == _mtime(project_dir, at[0]) and at not in named:
                        differs.add(LOG)
                    else:
                        beside = True
        stands = _cursor(cursor)
        if stands is None or stands < nowe:
            if others or now_open:
                beside = True
            else:
                differs.add(CURSOR)
        if own is not None and inflight.window_start(os.path.join(sroot, sid), key) == own:
            if others or now_open:
                beside = True            # a reader of a call beside this one can hold the file against the delete (Windows)
            else:
                differs.add(inflight.DIRNAME)
        if differs:
            return " ".join(sorted(differs))
        return None if beside else ""

    return b"", commit, unlike
