#!/usr/bin/env python3
"""Keep a released unit's uncommitted edits with its goal, then restore them ().

  py -3 core/scripts/release_wip.py save    <goal-id> [--source world|agent]
  py -3 core/scripts/release_wip.py restore <goal-id> [--source world|agent]

aspirations-release.sh runs `save` before the release POST and `restore` after a release the
daemon really made. TRIAL-GATED: both do nothing unless agents/<agent>/session/release-wip-trial
exists. FAIL-OPEN: an error prints one stderr line and leaves the tree as it was; the release goes
ahead either way. stdout stays empty, because the wrapper's callers parse its stdout.

WHY. A unit that ends without a close (a worker release, a held-progress hand-back) left its
uncommitted edits in the Body's tree. The next holder, on another box, started from nothing:
g-115-15991 ran 7.5 h on one Body and 5.5 h on the next, and each hand-back left its edits behind.
And the session-scoped close commit (iteration-commit.sh --session-sid) stages every path the SAME
session recorded, so a later goal's close on that Body could ship them under the wrong goal id
(measured 2026-11-26: two Bodies carried such files, recorded under their current session).

WHICH FILES. A tracked file that differs from HEAD belongs to this unit only when every edit record
for it newer than its last commit is this session's, made at or after the goal's claimed_at, and
names no other goal. Any other record (another session, the Bash recorder's ambiguous or
unattributed rows, an earlier unit of this session) leaves the file alone, and so does no record.
Untracked files are left alone. Every file left alone is named in the note.

ORDER (archive before restore). `save` appends one patch to the goal's progress_note, read back by
goal-field-append.sh, keeps a copy under agents/<agent>/sessions/<sid>/release-wip/, and writes a
pending record with each file's diff hash. `restore` runs only after the release, and only when
every saved file still hashes to what was saved; it then checks the files out from HEAD.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

TRIAL_MARKER = "release-wip-trial"
NOTE_CAP = 24000  # patch bytes carried in a progress_note; a larger patch stays local and unrestored
TAG = "[release-wip]"
BEGIN = "----- BEGIN release-wip patch {goal} {sid8} -----"
END = "----- END release-wip patch -----"


def say(msg: str) -> None:
    print(f"{TAG} {msg}", file=sys.stderr)


def git(root: Path, *args: str, binary: bool = False):
    proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True, timeout=120)
    if proc.returncode != 0:
        raise RuntimeError(f"git {args[0]} rc={proc.returncode}: {proc.stderr.decode(errors='replace')[:200]}")
    return proc.stdout if binary else proc.stdout.decode("utf-8", errors="replace")


def diff_bytes(root: Path, paths) -> bytes:
    return git(root, "diff", "--binary", "HEAD", "--", *paths, binary=True)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_rows(log: Path) -> list:
    rows = []
    try:
        with open(log, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                if isinstance(o, dict) and o.get("file"):
                    rows.append(o)
    except OSError:
        pass
    return rows


def classify(root: Path, rows: list, sid: str, goal: str, claimed_at: str):
    """(unit, left) for the tracked files that differ from HEAD. `left` maps path -> why."""
    try:
        from _cross_agent_attribution_filter import _normalize_rel_path
    except Exception:
        def _normalize_rel_path(p, _root):
            return p
    by_path = {}
    for r in rows:
        by_path.setdefault(_normalize_rel_path(str(r["file"]), str(root)), []).append(r)
    unit, left = [], {}
    for p in [x for x in git(root, "diff", "--name-only", "HEAD").splitlines() if x]:
        ct = git(root, "log", "-1", "--format=%ct", "--", p).strip()
        last = int(ct) if ct.isdigit() else 0
        recs = []
        for r in by_path.get(p, []):
            try:
                if int(r.get("mtime") or 0) > last:
                    recs.append(r)
            except (TypeError, ValueError):
                continue
        if not recs:
            left[p] = "no edit record"
            continue
        why = None
        for r in recs:
            if r.get("sid") != sid or r.get("candidates"):
                why = "edited by another session"
            elif str(r.get("edit_ts") or "") < claimed_at:
                why = why or "edited before this claim"
            elif (r.get("goal_id") or "") not in ("", goal):
                why = why or f"recorded under {r.get('goal_id')}"
        if why:
            left[p] = why
        else:
            unit.append(p)
    return unit, left


def fresh_goal(goal: str, source: str) -> dict:
    from worker_execute import _fresh_goal_record  # one reader for the holder check (guard-5423)
    return _fresh_goal_record(goal, source)


def append_note(goal: str, source: str, marker: str, note_file: Path) -> bool:
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv
    proc = subprocess.run(bash_cmd(str(HERE / "goal-field-append.sh"), "--source", source, goal,
                                   "progress_note", marker, "--value-file", str(note_file)),
                          capture_output=True, text=True, timeout=300)
    try:
        out = json.loads(proc.stdout)
    except ValueError:
        return False
    return (proc.returncode == 0 and out.get("ok") is True and out.get("changed") is True
            and out.get("confirm_read") == "agreed")


def wip_dir(agent: str, sid: str) -> Path:
    from _paths import agent_session_dir
    return agent_session_dir(agent, sid) / "release-wip"


def edit_log(agent: str) -> Path:
    from _paths import agent_state_dir
    return agent_state_dir(agent) / "uncommitted-edits.jsonl"


def save(goal: str, source: str, agent: str, sid: str, root: Path) -> str:
    rec = fresh_goal(goal, source)
    if rec.get("status") != "in-progress" or rec.get("claimed_by_sid") != sid:
        return "skip: this session does not hold the goal"
    claimed_at = str(rec.get("claimed_at") or "")
    if not claimed_at:
        return "skip: the goal has no claimed_at"
    unit, left = classify(root, read_rows(edit_log(agent)), sid, goal, claimed_at)
    untracked = [x for x in git(root, "ls-files", "--others", "--exclude-standard").splitlines() if x]
    if not unit:
        return f"nothing to save ({len(left)} changed file(s) left alone as not this unit's)"
    patch = diff_bytes(root, unit)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    d = wip_dir(agent, sid)
    d.mkdir(parents=True, exist_ok=True)
    local = d / f"{goal}-{stamp}.patch"
    local.write_bytes(patch)
    host, sid8 = socket.gethostname(), sid[:8]
    numstat = git(root, "diff", "--numstat", "HEAD", "--", *unit)
    plus = sum(int(a) for a, *_ in (ln.split("\t") for ln in numstat.splitlines()) if a.isdigit())
    minus = sum(int(b) for _, b, *_ in (ln.split("\t") for ln in numstat.splitlines()) if b.isdigit())
    keep = len(patch) <= NOTE_CAP
    lines = [f"{stamp} release-wip (session {sid8}, host {host}): this unit's uncommitted edits at release, "
             f"{len(unit)} file(s) (+{plus}/-{minus}): {', '.join(unit)}. Copy on that box: {local} "
             f"(sha256 {sha(patch)[:16]})."]
    if keep:
        lines.append("They were restored from HEAD on that box after the release. To continue from them: save "
                     "the block between the markers to a file, then git apply --check <file> && git apply <file>.")
    else:
        lines.append(f"The patch ({len(patch)} bytes) is too large for this note, so it is kept only in that copy "
                     f"and the files were NOT restored.")
    if left or untracked:
        named = [f"{p} ({w})" for p, w in sorted(left.items())][:12] + [f"{p} (untracked)" for p in untracked][:6]
        lines.append("Left in place, not this unit's: " + "; ".join(named) + ".")
    text = "\n".join(lines)
    if keep:
        text += "\n" + BEGIN.format(goal=goal, sid8=sid8) + "\n" + patch.decode("utf-8", errors="replace") + END
    note_file = d / f"{goal}-{stamp}.note.txt"
    note_file.write_text(text + "\n", encoding="utf-8")
    if not append_note(goal, source, f"release-wip-{sid8}-{stamp}", note_file):
        return f"not saved to the goal (the progress_note append was not confirmed); files left in place, copy at {local}"
    if not keep:
        return f"patch too large for the note ({len(patch)} bytes); files left in place, copy at {local}"
    pending = {"goal": goal, "sid": sid, "saved_at": stamp, "patch": str(local), "sha256": sha(patch),
               "paths": {p: sha(diff_bytes(root, [p])) for p in unit}}
    (d / f"{goal}.pending.json").write_text(json.dumps(pending, indent=1), encoding="utf-8")
    return f"saved {len(unit)} file(s) (+{plus}/-{minus}) into {goal}'s progress_note and {local}; restored after the release"


def restore(goal: str, agent: str, sid: str, root: Path) -> str:
    pend = wip_dir(agent, sid) / f"{goal}.pending.json"
    if not pend.is_file():
        return ""
    data = json.loads(pend.read_text(encoding="utf-8"))
    paths = data.get("paths") or {}
    moved = [p for p, h in paths.items() if sha(diff_bytes(root, [p])) != h]
    if moved:
        pend.rename(pend.with_suffix(".skipped.json"))
        return f"not restored: {', '.join(moved)} changed after the save (the saved copy is still in the note)"
    git(root, "checkout", "HEAD", "--", *paths)
    still = [x for x in git(root, "diff", "--name-only", "HEAD", "--", *paths).splitlines() if x]
    pend.rename(pend.with_suffix(".done.json"))
    if still:
        return f"restore incomplete: {', '.join(still)} still differ from HEAD"
    return f"restored {len(paths)} file(s) from HEAD; the edits are in {goal}'s progress_note"


def main(argv: list) -> int:
    if len(argv) < 2 or argv[0] not in ("save", "restore"):
        say("usage: release_wip.py save|restore <goal-id> [--source world|agent]")
        return 0
    op, goal = argv[0], argv[1]
    source = argv[argv.index("--source") + 1] if "--source" in argv[2:-1] else "world"
    agent, sid = os.environ.get("MIND_AGENT", "").strip(), os.environ.get("MIND_SID", "").strip()
    try:
        from _paths import PROJECT_ROOT, agent_state_dir
        if not (agent and sid and (agent_state_dir(agent) / TRIAL_MARKER).is_file()):
            return 0
        msg = (save(goal, source, agent, sid, Path(PROJECT_ROOT)) if op == "save"
               else restore(goal, agent, sid, Path(PROJECT_ROOT)))
    except Exception as exc:  # fail-open: the release must never depend on this step
        msg = f"{op} failed ({type(exc).__name__}: {str(exc)[:160]}); the tree was left as it was"
    if msg:
        say(msg)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
