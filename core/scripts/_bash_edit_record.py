"""_bash_edit_record.py -- the engine of bash-edit-record: log the neutral framework files a Bash call changed ( u12, u29).

One implementation, two callers:
  * bash-edit-record.py, the body of bash-edit-record.sh (u12). The wrapper settles the agent, the cursor window and the session id in
    bash, then starts that file once per Bash call; it reads the settled values from its environment and calls record().
  * the daemon's POST /v1/hooks/eval (u29, mind_api/src/endpoints/hooks_eval.py, hook bash-edit-record on PostToolUse). The handler
    settles the same three things from the envelope and calls record() with the same arguments, so what a call appends to
    uncommitted-edits.jsonl is the script's by construction. test_hook_eval_bash_edit_record.py drives both and compares every byte.

_bash_inflight and _edit_record_skip are imported inside record() with the fall-backs the body always had, so a missing or broken helper
never blocks the command. In the daemon both are already in sys.modules and the import is a lookup.

Fail-open (guard-141): nothing here may block the command. The CLI caller discards stderr and `|| true`s the exit; the daemon caller
answers the silent pass whatever happens in here.
"""
import json
import os
import time

# A session id is a uuid; anything else is dropped rather than written.
_SID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")

# Only the last TAIL_BYTES of the log are read (, guard-875). A candidate
# has mtime > cursor, so its writer's row was appended after the cursor was last
# advanced and sits among the last rows. The log has no bound of its own (157,602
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


def _logged_rows(logp):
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


def record(*, proot, logp, cur, nowe, sid, sroot, key):
    """Append one row to the edit log for every neutral file under core/ and .claude/ whose mtime is in (cur, nowe + 2] and not yet logged.

    proot  the project root                            logp  the agent's uncommitted-edits.jsonl
    cur    the cursor: the last scan, whole epoch s    nowe  now, whole epoch seconds
    sid    the session whose Bash call just ended      sroot the agent's sessions/ directory
    key    the window key of that command ('' = none)
    Returns the number of rows appended.
    """
    sid = clean_sid(sid)
    sroot = (sroot or "").strip()
    key = (key or "").strip()

    # Close this command's window first so its start counts below; every window
    # still open is a command some session of this agent is running right now.
    # Without the module nothing is credited to anyone (sid ""), never the old
    # first-to-finish stamp: a missing record is listed at commit, a wrong one ships.
    try:
        import _bash_inflight
        attribute = _bash_inflight.attribute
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
    # The tail is read on the FIRST candidate and not before (u12): it is only ever compared
    # with a candidate, and almost every Bash call changes no framework file, so the 6,000 rows
    # of json.loads (19 ms on a loaded box, 861 KB of log) were parsed to compare with nothing.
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
                    seen = _logged_rows(logp)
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
            return 0
    return len(new_entries)
