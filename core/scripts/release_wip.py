#!/usr/bin/env python3
"""The unfinished edits of a goal leave the tree together with the goal (, ).

  py -3 core/scripts/release_wip.py mark <goal-id> [--source world|agent]             prints which files are the goal's
  py -3 core/scripts/release_wip.py park <goal-id> [--source world|agent] < <that>    parks them

aspirations-release.sh runs `mark` before the release POST, because the release clears what says whose edits these
are (the holder and claimed_at), and `park` after a release the daemon really made. `park` goes through
park_change.py, the one way to park a change: the patch goes to world/audit-reports/<goal>/ and is read back, and the
files go back to HEAD. Then the goal's progress_note says where the patch is and what stayed in the tree. FAIL-OPEN: an
error prints one stderr line, and the release goes ahead either way.

WORKER BODIES ONLY; the wrapper asks for the role. A worker commits and publishes what is to travel before it lets a
unit go (worker-loop Phase 3.8), so what is left then is unfinished. A main session is the other way round:
`iteration-close.sh --status released` skips the commit, and its edits land with its next close, so parking them would
keep finished work off main.

NOTHING IS TAKEN while a merge is not finished: the Bash recorder books the files a merge brings under the merging
session, and putting those back would undo them on main. Nor while a conflict is not settled. Nor while a test run
holds the tree lock, this session's own or another's: no file may change under it, and Phase 3.8 has a worker leave even
finished work uncommitted while another session's goes on.

WHY. A unit that ends without a close (a worker release, a held-progress hand-back) left its uncommitted edits in the
Body's tree. The next holder, on another box, started from nothing: g-115-15991 ran 7.5 h on one Body and 5.5 h on the
next, and each hand-back left its edits behind. And the Body met them again at the close of a later goal: on
2026-12-25 a worker committed such a change as "wip" to get past the check for uncommitted work, and one push later
no agent could write the shared goal list (g-378-20032).

WHICH FILES. A tracked file that differs from HEAD is the goal's only when every edit record of it that can still be
uncommitted is this session's and names this goal. "Can still be uncommitted" is the rule of
_cross_agent_attribution_filter.py: made after the file's last commit landed here, and not the write of a merge. The
logs of all agents on this box are read. A record without a goal (the Bash recorder never knows it) counts when it was
made since the claim, and the session holds no second goal and has let none go in that time. Any other record leaves the
file alone, and so do no record, a deletion (it may be half of a rename) and a change made after `mark`. New files and
the state under agents/ stay where they are. The note names what stayed, at most twelve files and the goal's new ones
first, because the patch does not hold them.

TWO THINGS IT TAKES THAT ARE NOT UNFINISHED EDITS OF THIS GOAL, and they too are in the patch and in the note: an edit
without a goal that another goal left behind, one closed since the claim or freed by another route than this script, and
finished work whose commit waited for a test run that ended just before the release.

One line per release that met changed files, one per parking and one per error: core/logs/release-wip.jsonl (this box)."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import park_change  # noqa: E402

STORE_WAIT = 60  # seconds for one store call: worker_execute.py gives the whole release 300


def say(text: str) -> None:
    with contextlib.suppress(OSError):  # a caller's time limit can end the wrapper before this step
        print(f"[release-wip] {text}", file=sys.stderr)


def notes_file() -> Path:
    return park_change.ROOT / "core" / "logs" / "release-wip.jsonl"


def note_down(goal: str, sid: str, **facts) -> None:
    notes_file().parent.mkdir(parents=True, exist_ok=True)
    with open(notes_file(), "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()), "goal": goal, "sid": sid, **facts}) + "\n")


def rows_of(log: Path):
    with contextlib.suppress(FileNotFoundError), open(log, encoding="utf-8", errors="replace") as f:
        for line in f:
            with contextlib.suppress(ValueError):
                row = json.loads(line)
                if isinstance(row, dict):
                    yield row


def changed() -> list:
    """The tracked files that differ from HEAD, without the state under agents/."""
    out = park_change.git("diff", *park_change.PLAIN, "--name-only", "-z", "HEAD").decode("utf-8")
    return [n for n in out.split("\0") if n and not n.startswith("agents/")]


def new_files() -> list:
    """The files HEAD does not have, without what git ignores and the state under agents/."""
    out = park_change.git("status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all").decode("utf-8")
    return [e[3:] for e in out.split("\0") if (e[:1] == "?" or "A" in e[:2]) and not e[3:].startswith("agents/")]


def fingerprint(name: str) -> str:
    """The content a file has now; '' where there is no file (gone, or a folder took its name)."""
    path = park_change.ROOT / name
    if path.is_symlink():
        return hashlib.sha256(os.readlink(path).encode()).hexdigest()
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def edit_logs() -> list:
    from _paths import agents_root
    return sorted(agents_root().glob("*/session/uncommitted-edits.jsonl"))


def edit_records(names: list) -> dict:
    """The edit records of these files, by file."""
    from _cross_agent_attribution_filter import _normalize_rel_path
    records = {name: [] for name in names}
    for log in edit_logs():
        for row in rows_of(log):
            records.get(_normalize_rel_path(row.get("file"), str(park_change.ROOT)), []).append(row)
    return records


def live(name: str, rows: list):
    """The records of this file whose change can still be uncommitted here."""
    from _cross_agent_attribution_filter import _may_be_merge_write, _witness, last_landing, row_is_live
    since, strict = last_landing(park_change.ROOT, name)
    for row in rows:
        try:
            mtime = int(row.get("mtime"))
        except (TypeError, ValueError):
            mtime = None
        if row_is_live(mtime, since, strict) and not _may_be_merge_write(mtime, _witness(row), since, park_change.ROOT):
            yield row


def under_test(sid: str) -> bool:
    """True while a test run holds the tree lock, this session's own or another's."""
    import tree_lock
    lock = tree_lock.evaluate(tree_lock.read_lock(park_change.ROOT), sid)
    return bool(lock["blocked"] or lock.get("live"))


def held_goals(sid: str) -> list:
    """The goals this session holds, as the store has them now."""
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv
    done = subprocess.run(bash_cmd(str(HERE / "aspirations-query.sh"), "--goal-field", "claimed_by_sid", sid, "--full"),
                          capture_output=True, text=True, timeout=STORE_WAIT)
    return json.loads(done.stdout)


def why_not(row: dict, sid: str, goal: str, claimed_at: str, alone: bool):
    """Why this record does not make its file the goal's; None when it does."""
    if row.get("sid") != sid or row.get("candidates"):
        return "edited by another session"
    if row.get("goal_id"):
        return None if row["goal_id"] == goal else f"recorded under {row['goal_id']}"
    if str(row.get("edit_ts") or "") < claimed_at:
        return "edited before this claim"
    return None if alone else "recorded without a goal, and this session held others too"


def classify(names: list, fresh: list, *whose):
    """(the goal's files among the changed ones, {a file that stays: why}), the goal's new files first."""
    records = edit_records(names + fresh)
    left = {n: "a new file, not in the patch" for n in fresh if any(why_not(row, *whose) is None for row in records[n])}
    mine = []
    for name in names:
        rows = list(live(name, records[name]))
        reasons = [why for why in (why_not(row, *whose) for row in rows) if why] if rows else ["no edit record"]
        if not fingerprint(name):
            reasons = ["deleted here, it may be half of a rename"]
        if reasons:
            left[name] = reasons[0]
        else:
            mine.append(name)
    return mine, left


def append_note(goal: str, source: str, marker: str, text: str) -> bool:
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv
    with tempfile.TemporaryDirectory() as tmp:
        file = Path(tmp) / "note.txt"
        file.write_text(text + "\n", encoding="utf-8")
        done = subprocess.run(bash_cmd(str(HERE / "goal-field-append.sh"), "--source", source, goal, "progress_note", marker,
                                       "--value-file", str(file)), capture_output=True, text=True, timeout=STORE_WAIT)
    return done.returncode == 0


def mark(goal: str, source: str, sid: str) -> str:
    names = changed()
    if not names:
        return ""

    def stop(why: str) -> str:
        note_down(goal, sid, op="mark", changed=len(names), stopped=why)
        say(f"{why}, so {goal} is let go and no edit is taken out of the tree")
        return ""

    half_done = park_change.unfinished()
    if half_done:
        return stop(f"a {half_done} is not finished in this checkout")
    if park_change.git("ls-files", "--unmerged"):
        return stop("a conflict is not settled in this checkout")
    if under_test(sid):
        return stop("a test run holds the tree lock")
    held = held_goals(sid)
    this = [g for g in held if g.get("id") == goal and (g.get("source") or "world") == source and g.get("claimed_at")]
    if len(this) != 1:
        return stop("the store does not show it as this session's")
    claimed_at = this[0]["claimed_at"]
    # A goal let go a moment ago (a typed /stop lets all go, one after the other) may be whose edits these are.
    alone = len(held) == 1 and not any(r.get("sid") == sid and r.get("goal") != goal and r.get("at", "") >= claimed_at
                                       for r in rows_of(notes_file()))
    mine, left = classify(names, new_files(), sid, goal, claimed_at, alone)
    note_down(goal, sid, op="mark", mine=mine, left=left)
    return json.dumps({"files": {name: fingerprint(name) for name in mine}, "left": left}) if mine else ""


def park(goal: str, source: str, sid: str, marked: dict) -> None:
    from _paths import WORLD_DIR
    held = under_test(sid)  # it can have begun since `mark`
    files = [name for name, was in marked["files"].items() if not held and fingerprint(name) == was]
    why = "a test run holds the tree lock" if held else "changed while the goal was let go"
    left = {**marked["left"], **{name: why for name in marked["files"] if name not in files}}
    out, err = io.StringIO(), io.StringIO()
    if files:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            park_change.main([goal, *(str(park_change.ROOT / name) for name in files)])
    said = (out.getvalue() + err.getvalue()).strip() or f"nothing is parked, every file stays: {why}"
    say(said)
    parked = [line for line in said.split("\n") if line.startswith(("parked ", "park-change: the files are back"))]
    noted = bool(parked) and append_note(goal, source, f"parked-{sid[:8]}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}", (
        f"Let go by session {sid[:8]} on {socket.gethostname().lower()} with unfinished edits of this goal in the tree. "
        f"{parked[0].replace(str(WORLD_DIR) + os.sep, 'world/')}. To go on with them: git apply --3way <that patch>."
        + "".join(f" Still in the tree there: {name} ({why})." for name, why in list(left.items())[:12])))
    note_down(goal, sid, op="park", parked=bool(parked), noted=noted, said=(parked or [said])[0][:600], left=left)
    if parked and not noted:
        say(f"{goal}'s progress_note could not be written: say there where the patch is")


def main(argv: list) -> int:
    if len(argv) < 2 or argv[0] not in ("mark", "park"):
        say("usage: release_wip.py mark|park <goal-id> [--source world|agent]")
        return 0
    op, goal = argv[0], argv[1]
    source = argv[argv.index("--source") + 1] if "--source" in argv[2:-1] else "world"
    sid = os.environ.get("MIND_SID", "").strip()
    if not (park_change.ROOT / ".git").exists():
        return 0
    try:
        if op == "mark":
            print(mark(goal, source, sid), end="")
        else:
            park(goal, source, sid, json.load(sys.stdin))
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - fail-open: the release must never depend on this step
        failed = f"{type(exc).__name__}: {str(exc)[:200]}"
        say(f"{op} failed ({failed}), and {goal} is let go all the same")
        with contextlib.suppress(OSError):
            note_down(goal, sid, op=op, failed=failed)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
