"""_bash_edit_record.py -- the engine of bash-edit-record: log the neutral framework files a Bash call changed ( u12, u29).

One implementation, three callers:
  * bash-edit-record.py, the body of bash-edit-record.sh (u12). The wrapper settles the agent, the cursor window and the session id in
    bash, then starts that file once per Bash call; it reads the settled values from its environment and calls record().
  * the daemon's POST /v1/hooks/eval (u29, mind_api/src/endpoints/hooks_eval.py, hook bash-edit-record on PostToolUse). The handler
    settles the same three things from the envelope and calls record() with the same arguments, so what a call appends to
    uncommitted-edits.jsonl is the script's by construction. test_hook_eval_bash_edit_record.py drives both and compares every byte.
  * _bash_edit_record_fast.py, the hook dispatcher's in-process answer (g-378-19178): record() in its two halves, find_rows() to say
    what a call would append and write_rows() for the day a kind of box is answered with it.

_bash_inflight and _edit_record_skip are imported inside the functions with the fall-backs the body always had, so a missing or broken
helper never blocks the command. In the daemon both are already in sys.modules and the import is a lookup.

Several agents can share a checkout, and each one's scan finds every change in it, whoever made it (g-378-17490). So the scan reads what
the others know (_other_agents) and never names this agent alone for a change that a command of another agent can have made.

Fail-open (guard-141): nothing here may block the command. The CLI caller discards stderr and `|| true`s the exit; the daemon caller
answers the silent pass whatever happens in here.
"""
import json
import os
import time

# A session id is a uuid; anything else is dropped rather than written.
_SID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")

# Only the last TAIL_BYTES of the log are read (, guard-875). A candidate
# has mtime >= cursor, so its writer's row was appended about when the cursor was last
# advanced, or later, and sits among the last rows. The log has no bound of its own (157,602
# rows and 26.9 MB on one box: 0.3 s of json.loads on every Bash call). A row older
# than the window is not seen, and its change is recorded a second time: a duplicate,
# never a loss. The row the window cuts through is not valid JSON and is skipped
# like any other.
TAIL_BYTES = 1 << 20


def clean_sid(sid):
    """The session id as it may be written: stripped (a Windows python may leave a trailing \\r), or '' when any character is outside the set."""
    sid = (sid or "").strip()
    return sid if all(c in _SID_CHARS for c in sid) else ""


def payload_key(doc):
    """The window key of the command in a parsed hook payload; '' when the payload or the command cannot be read."""
    try:
        from _bash_inflight import command_key
        return command_key((doc.get("tool_input") or {}).get("command") or "")
    except Exception:
        return ""


# A junction of Windows can lead out of the project, or back into it without end. os.walk enters one; this walk does not, from Python
# 3.12 on, which is where a directory entry can tell one (guard-7887).
_is_junction = getattr(os.DirEntry, "is_junction", lambda entry: False)


def _changed_files(proot, since, until, skip_dir):
    """(project-relative path, mtime) of every file under core/ and .claude/ last written in [since, until], in whole epoch seconds.

    The order and the rules of os.walk: the files of a directory before its subdirectories, a link to a directory neither entered nor
    named, and a junction like a link; a directory that cannot be read is passed over. The time is the one in the directory entry,
    which Windows hands over with the listing: a stat of every file was nine tenths of the walk there (4,702 files: 0.71 s against
    0.08 s, 2026-12-17). An entry can be old only while some process still holds the file open for writing. What that hides is a change
    without a row. Only a session-scoped commit lists such a change instead of staging it: the per-goal close passes no session scope and
    its partner filter needs the row, so it can stage another agent's unfinished write.
    """
    stack = [(os.path.join(proot, root), root) for root in (".claude", "core")]
    while stack:
        path, rel_dir = stack.pop()
        below = []
        try:
            with os.scandir(path) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir():
                            if not (entry.is_symlink() or _is_junction(entry) or skip_dir(rel_dir, entry.name)):
                                below.append((entry.path, rel_dir + "/" + entry.name))
                            continue
                        m = int(entry.stat().st_mtime)
                    except Exception:
                        continue
                    if since <= m <= until:
                        yield rel_dir + "/" + entry.name, m
        except OSError:
            continue
        stack.extend(reversed(below))


def _tail_rows(logp):
    """[((file, mtime), row)] of the last rows of an edit log; [] when there is none."""
    rows = []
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
                rows.append(((str(e.get("file") or "").replace("\\", "/"), int(e.get("mtime"))), e))
            except Exception:
                pass
    except FileNotFoundError:
        pass
    except Exception:
        pass
    return rows


def _logged_rows(logp):
    return {change for change, _ in _tail_rows(logp)}


def _other_agents(logp, sroot, open_windows):
    """What the other agents of this checkout know of its changes: each keeps a log and sessions where this one has its own.

    Returns (edited, running). edited: the changes one of them logged with its Write/Edit recorder (`rec`), so each has its author's row.
    running(change): {(agent, sid)} of their commands at the second of the change: the ones that still run, and the ones that have ended,
    known by the row their own scan wrote for this change.
    """
    edited, ended, windows = set(), {}, []
    session_dir, log_name = os.path.split(logp)
    agent_dir, session_name = os.path.split(session_dir)
    agents_dir, me = os.path.split(agent_dir)
    try:
        names = [name for name in os.listdir(agents_dir) if name != me]
    except OSError:
        names = []
    for name in names:
        for change, row in _tail_rows(os.path.join(agents_dir, name, session_name, log_name)):
            if row.get("rec"):
                edited.add(change)
            else:
                ended.setdefault(change, set()).update((name, s) for s in [row.get("sid"), *(row.get("candidates") or [])] if s)
        if sroot:
            sessions = os.path.join(agents_dir, name, os.path.basename(sroot))
            windows.extend((name, s, start) for s, start in open_windows(sessions))

    def running(change):
        return ended.get(change, set()) | {(name, s) for name, s, start in windows if int(start) <= change[1]}

    return edited, running


def find_rows(*, proot, logp, cur, nowe, sid, sroot, key, knowledge=None):
    """The half of record() that only reads: the rows it would append, in the order of the walk.

    proot  the project root                            logp  the agent's uncommitted-edits.jsonl ('' = an empty log)
    cur    the cursor: the last scan, whole epoch s    nowe  now, whole epoch seconds
    sid    the session whose Bash call just ended      sroot the agent's sessions/ directory
    key    the window key of that command ('' = none)
    knowledge  a list that takes what _other_agents() answered for this walk, for a caller that asks again later
    """
    sid = clean_sid(sid)
    sroot = (sroot or "").strip()
    key = (key or "").strip()

    # Every window still open is a command some session of this agent is running right now. This command's own counts as well, expired
    # or not: write_rows() closes it only after the rows are in the log. Without the module nothing is credited to anyone (sid ""),
    # never the old first-to-finish stamp: a missing record is listed at commit, a wrong one ships.
    try:
        import _bash_inflight
        attribute, open_windows = _bash_inflight.attribute, _bash_inflight.open_windows
        windows = open_windows(sroot) if sroot else []
        own_start = (_bash_inflight.window_start(os.path.join(sroot, sid), key)
                     if sroot and sid and key else None)
        if own_start is not None:
            windows.append((sid, own_start))
    except Exception:
        windows = []

        def attribute(mtime, windows):
            return "", []

        def open_windows(sessions_root):
            return []

    # Without the module the walk skips only the names it skipped before the list
    # existed: extra rows are noise, a dropped edit is not.
    try:
        from _edit_record_skip import SKIP_FILES as skip_files, skip_dir
    except Exception:
        skip_files = ()

        def skip_dir(rel_dir, name):
            return name in (".git", ".python-shim", "__pycache__", "node_modules", ".pytest_cache")

    # Dedup on (file, mtime) against what is already logged (the Write/Edit
    # recorder + prior runs). A change already recorded, by its writer's own
    # recorder, keeps that record's sid.
    #
    # The tail is read on the FIRST candidate and not before (u12): it is only ever compared
    # with a candidate, and almost every Bash call changes no framework file, so the 6,000 rows
    # of json.loads (19 ms on a loaded box, 861 KB of log) were parsed to compare with nothing.
    # The windows are read before it: see write_rows().
    seen = None
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%S")
    new_entries = []
    # [cursor, now]; +2s slack absorbs same-second clock granularity. The cursor's own second is in the window: the last scan ended
    # somewhere inside it, and a file written after that scan in the same second was once logged by nobody. What the last scan did
    # log is known by its row.
    for rel, m in _changed_files(proot, cur, nowe + 2, skip_dir):
        if rel in skip_files:
            continue
        if seen is None:
            seen = _logged_rows(logp)
            edited, running = _other_agents(logp, sroot, open_windows)
            if knowledge is not None:
                knowledge.append((edited, running))
            seen |= edited
        if (rel, m) in seen:
            continue
        seen.add((rel, m))
        rec_sid, cands = attribute(m, windows)
        entry = {"file": rel, "mtime": m, "edit_ts": now_iso, "goal_id": "", "sid": rec_sid}
        # A command of this agent ran at that second. If one of another agent did too, the change can be either's.
        rivals = running((rel, m)) if rec_sid or cands else None
        if rivals:
            entry["sid"] = ""
            entry["other_agents"] = sorted({name for name, _ in rivals})
            cands = sorted({s for _, s in rivals}.union(cands or [rec_sid]))
        if cands:
            entry["candidates"] = cands
        new_entries.append(entry)
    return new_entries


def write_rows(logp, rows, *, sid, sroot, key, started):
    """The half of record() that writes: the rows appended to the log, and then the window of this command closed.

    The order keeps a change from being stamped with the wrong session: a scan of another call that runs at the same time reads the
    windows before the log, so it finds this window still open or these rows in the log. With the window closed first it could find
    neither, and credit the change to its own session. "started" is the start of the window as it was before the scan (None = there
    was none): a command of the same text begun since then has written its own over it, and that one stays open.
    Returns the number of rows appended.
    """
    try:
        if rows:
            try:
                with open(logp, "a", encoding="utf-8") as f:
                    for e in rows:
                        f.write(json.dumps(e, separators=(",", ":")) + "\n")
            except Exception:
                return 0
        return len(rows)
    finally:
        _close_window(sroot, sid, key, started)


def _window_start(sroot, sid, key):
    """The start of the window of this command, or None when there is none or it cannot be read."""
    try:
        sroot, sid, key = (sroot or "").strip(), clean_sid(sid), (key or "").strip()
        if sroot and sid and key:
            import _bash_inflight
            return _bash_inflight.window_start(os.path.join(sroot, sid), key)
    except Exception:
        pass
    return None


def _close_window(sroot, sid, key, started):
    try:
        if started is not None and _window_start(sroot, sid, key) == started:
            import _bash_inflight
            _bash_inflight.close_window(os.path.join((sroot or "").strip(), clean_sid(sid)), (key or "").strip())
    except Exception:
        pass


def record(*, proot, logp, cur, nowe, sid, sroot, key):
    """Append one row to the edit log for every neutral file under core/ and .claude/ whose mtime is in [cur, nowe + 2] and not yet
    logged, then close the window of the command (find_rows names the arguments). Returns the number of rows appended."""
    started = _window_start(sroot, sid, key)
    try:
        rows = find_rows(proot=proot, logp=logp, cur=cur, nowe=nowe, sid=sid, sroot=sroot, key=key)
    except Exception:
        write_rows(logp, [], sid=sid, sroot=sroot, key=key, started=started)   # a scan that fails still ends its command's window
        raise
    return write_rows(logp, rows, sid=sid, sroot=sroot, key=key, started=started)
