"""Before the composite layout of a shared store is written: can the OTHERS read it? ()

WHY. On 2026-12-25 the shared goal list became unreadable for the whole fleet three times. Twice a store service
had loaded an uncommitted edit of _owncloud_composite.py, once the same edit had been pushed to the main branch. Its
head could be read back only by the process that wrote it. `split` proves its round trip inside that one process, so
it said yes each time.

WHAT. `refusal(head, segments, raw)` returns None when the head may be written, else one sentence that says why not;
the backend then writes the plain whole-file layout, which every reader takes. Two tests, in this order:

1. PARTS. Every part of the head must be a known part of composite-v1 or be named in OWNCLOUD_COMPOSITE_LAYOUTS
   (comma list, e.g. "segment:census"), which stands in the shared .claude/settings.json. So a layout with new parts
   takes two steps: first the readers land everywhere, later the switch.
2. PROOF. A separate process with the committed code (origin/main; HEAD where there is no such ref) joins the
   head and its segments to the same bytes. A separate process, because a value made at process start must differ there.

COST. The proof takes a second or two, so a passed proof is kept on this box (`_state_path`), under the code this process
loaded, the committed code it was read back with, and the shapes the head had. A write whose shapes are all proven
pays one JSON parse of the head. A failed proof is kept for RETRY_S, so a refused box does not pay it on every write.

A refusal is written to the daemon's log and to a marker file (`marker_path`), which aspirations-claim.sh and
aspirations-release.sh print: the worker on that box is the one who can put the file back."""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Mapping, Optional

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
_LOG = logging.getLogger("owncloud")
CODE = ("_owncloud_composite.py", "_owncloud_codec.py")           # decide what the stored bytes look like
STORE_CODE = CODE + ("owncloud_backend.py", "storage_backend.py", "coordination_merge.py", "_composite_layout_guard.py")
MAIN = "origin/main"
PARTS_ENV = "OWNCLOUD_COMPOSITE_LAYOUTS"
REF_TTL_S = 300      # how long the committed code's ids are taken as read; git costs a few ms per look
OLD_ANSWER_S = 3600  # how long git's last answer stands for a head that is already proven, while git gives none
ASK_AGAIN_S = 30     # and how soon it is asked again then
RETRY_S = 600        # how long a failed proof stands before it is tried again with the same code
BUDGET_S = 8         # the time one whole answer may take: the writer holds the shared list's lock, and others give up on it after 10 s
_HEAD_KEYS = frozenset(("composite", "span", "joined_md5", "joined_bytes", "aspirations", "segments", "tails"))
_ENTRY_KEYS = frozenset(("md5", "bytes", "goals"))
_GOAL_RANGE = re.compile(r"(?:[0-9]+|x)\Z")


def _source_id() -> str:
    """The code this process runs, read when it is imported: a later edit on disk changes nothing in this process."""
    digest = hashlib.sha256()
    for name in CODE:
        digest.update((HERE / name).read_bytes())
    return digest.hexdigest()[:20]


LOADED = _source_id()
_lock = threading.Lock()
_ref: Optional[tuple] = None    # (read at, asked at, ref, blob ids)
_proven: dict = {}              # (code, committed code) -> set of shapes a separate process joined
_failed: dict = {}              # (code, committed code) -> (at, why)
_deadline: Optional[float] = None  # when the answer that is being worked out must be there; set by _answering only
_standing: dict = {}            # name -> the line of an alarm this process raised and whose cause still stands

_JOIN = """
import hashlib, json, sys
sys.path[:0] = [sys.argv[1], sys.argv[2]]
import _owncloud_composite as c
data = sys.stdin.buffer
sizes = json.loads(data.readline())
head = data.read(sizes["head"])
segments = {key: data.read(size) for key, size in sizes["segments"]}
print(hashlib.md5(c.join(head, segments)).hexdigest())
"""


def _state_dir() -> Path:
    return Path(os.environ.get("RUNTIME_DIR") or ROOT / "mind_api" / "state")


def _state_path() -> Path:
    return _state_dir() / "composite-layout-proof.json"


def marker_path() -> Path:
    return _state_dir() / "store-code-alarm.txt"


@contextlib.contextmanager
def _answering():
    """One thread at a time works out an answer, and it has BUDGET_S for all of it."""
    global _deadline
    with _lock:
        _deadline = time.monotonic() + BUDGET_S
        try:
            yield
        finally:
            _deadline = None


def _left(most: float) -> float:
    """How long the next command may take: `most`, or what is left of the answer's budget."""
    return most if _deadline is None else min(most, max(0.01, _deadline - time.monotonic()))


def _git(*args: str) -> bytes:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    done = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, timeout=_left(20), env=env)
    if done.returncode:
        raise OSError("git %s: %s" % (args[0], done.stderr.decode("utf-8", "replace").strip()[:200]))
    return done.stdout


def _committed(now: bool = False) -> tuple:
    """(ref, its blob ids) of the code the others run: origin/main, or HEAD in a checkout that has no such ref. A main
    that cannot be READ is not replaced by HEAD: that could be this box's own unfinished commit. While git gives no answer
    its last one stands for OLD_ANSWER_S, except for a caller that needs what is true `now`: it gets the OSError."""
    global _ref
    clock = time.monotonic()
    if _ref is not None and not now and clock - _ref[1] < (REF_TTL_S if _ref[0] == _ref[1] else ASK_AGAIN_S):
        return _ref[2:]
    try:
        ref = MAIN if _git("for-each-ref", "--format=%(refname)", "refs/remotes/" + MAIN).strip() else "HEAD"
        blobs = tuple(_git("rev-parse", *("%s:core/scripts/%s" % (ref, name) for name in CODE)).decode().split())
    except (OSError, subprocess.SubprocessError):
        if now or _ref is None or clock - _ref[0] > OLD_ANSWER_S:
            raise
        _ref = (_ref[0], clock) + _ref[2:]
        return _ref[2:]
    _ref = (clock, clock, ref, blobs)
    return ref, blobs


def _recall(blobs: tuple) -> str:
    """The key of (this code, that committed code), with what this box kept about the pair read in once."""
    key = ".".join((LOADED,) + tuple(b[:12] for b in blobs))
    if key not in _proven:
        record = _kept().get(key) or {}
        _proven[key] = set(record.get("shapes") or ())
        if record.get("failed") and 0 <= time.time() - record["at"] < RETRY_S:
            _failed[key] = (record["at"], record["failed"])
    return key


def shapes(head: bytes) -> tuple:
    """(parts composite-v1 does not have, every shape a proof must have seen). The type of each record field is a shape:
    a writer that puts a marker where a record held an object shows here."""
    doc = json.loads(head)
    new = {"head:" + key for key in doc if key not in _HEAD_KEYS}
    for key, entry in doc["segments"].items():
        kind = key.rpartition("/")[2]
        if not _GOAL_RANGE.match(kind):
            new.add("segment:" + kind)
        new.update("entry:" + field for field in entry if field not in _ENTRY_KEYS)
    seen = {"head:" + key for key in doc} | new
    for record in doc["aspirations"]:
        seen.update("record:%s:%s" % (key, type(value).__name__) for key, value in record.items())
    return new, seen


def _join_elsewhere(blobs: tuple, head: bytes, segments: Mapping[str, bytes]) -> str:
    """The md5 of what a new process with the committed code joins. Raises when it cannot."""
    with tempfile.TemporaryDirectory(prefix="layout-proof-") as folder:
        for name, blob in zip(CODE, blobs):
            (Path(folder) / name).write_bytes(_git("cat-file", "blob", blob))
        sizes = {"head": len(head), "segments": [[key, len(body)] for key, body in segments.items()]}
        feed = b"".join([json.dumps(sizes).encode("ascii"), b"\n", head, *segments.values()])
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "PYTHON"))}
        done = subprocess.run([sys.executable, "-c", _JOIN, folder, str(HERE)], input=feed, capture_output=True,
                              timeout=_left(BUDGET_S), env=env, cwd=folder)
    if done.returncode:
        said = done.stderr.decode("utf-8", "replace").strip().splitlines() or ["rc %d" % done.returncode]
        raise ValueError(said[-1][:300])
    return done.stdout.decode("ascii", "replace").strip()


def _kept() -> dict:
    try:
        doc = json.loads(_state_path().read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def _keep(key: str, record: dict) -> None:
    """Best effort: a proof that could not be kept is run again."""
    doc = {k: v for k, v in list(_kept().items())[-7:] if k != key}
    doc[key] = record
    _write(_state_path(), json.dumps(doc))


def _write(path: Path, text: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name("%s.%d.part" % (path.name, os.getpid()))
        part.write_text(text, encoding="utf-8")
        os.replace(part, path)
    except OSError as exc:
        _LOG.warning("composite layout guard: %s was not written: %s", path.name, exc)


def alarm(what: str, text: str) -> None:
    """Raise one alarm under a name; the marker file holds every alarm of this process that still stands."""
    _LOG.error("STORE CODE ALARM: %s", text)
    _standing[what] = "STORE CODE ALARM, %s: %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), text)
    _write(marker_path(), "".join(_standing.values()))


def lift(what: str) -> bool:
    """End the alarm of that name, when this process raised it: its cause is gone. True when there was one."""
    if _standing.pop(what, None) is None:
        return False
    if _standing:
        _write(marker_path(), "".join(_standing.values()))
    else:
        _unmark()
    return True


def _unmark() -> None:
    try:
        marker_path().unlink(missing_ok=True)
    except OSError as exc:
        _LOG.warning("%s was not removed: %s", marker_path().name, exc)


def refusal(head: bytes, segments, raw: bytes) -> Optional[str]:
    """None when the others can read this layout, else why it must not be written. `segments` is a callable that gives
    every segment of the head by its key; it is called only for a proof. Never raises: what cannot be shown
    within BUDGET_S is refused."""
    try:
        new, seen = shapes(head)
        allowed = {part.strip() for part in os.environ.get(PARTS_ENV, "").split(",")}
        if new - allowed:
            return ("the head has parts that composite-v1 does not have (%s). Put the readers on every box first, then "
                    "name the parts in %s in .claude/settings.json" % (", ".join(sorted(new - allowed)[:5]), PARTS_ENV))
        with _answering():
            if seen <= _proven[_recall(_committed()[1])]:
                return None
            # A head with something new in it is judged only against what git names NOW, never against an old answer.
            ref, blobs = _committed(now=True)
            key = _recall(blobs)
            if seen <= _proven[key]:
                return None
            if key in _failed and 0 <= time.time() - _failed[key][0] < RETRY_S:
                return _failed[key][1]
            late = False
            try:
                got = _join_elsewhere(blobs, head, segments())
                why = None if got == hashlib.md5(raw).hexdigest() else "it joins other bytes"
            except Exception as exc:  # noqa: BLE001 - whatever stopped the other process would stop every reader
                why, late = "%s: %s" % (type(exc).__name__, exc), isinstance(exc, subprocess.TimeoutExpired)
            if why is None:
                _failed.pop(key, None)
                _proven[key] |= seen
                _keep(key, {"at": time.time(), "shapes": sorted(_proven[key])})
                return None
            why = ("a separate process with the code of %s did not answer in %d s, so nothing shows that it can read this head"
                   % (ref, BUDGET_S) if late else
                   "a separate process with the code of %s cannot read the head this process made (%s)" % (ref, why))
            _failed[key] = (time.time(), why)
            _keep(key, {"at": time.time(), "failed": why, "shapes": sorted(_proven[key])})
            return why
    except Exception as exc:  # noqa: BLE001 - the plain layout is always readable, so doubt goes there
        return "the check could not run (%s: %s)" % (type(exc).__name__, exc)


def changed_store_code() -> list:
    """The store's own code files in this checkout that differ from its commit. OSError when git cannot say."""
    out = _git("diff", "--name-only", "HEAD", "--", *("core/scripts/" + name for name in STORE_CODE))
    return [line for line in out.decode("utf-8", "replace").splitlines() if line]


def check_start() -> None:
    """At the start of a store service: warn loudly when it has loaded store code that is not committed."""
    try:
        changed = changed_store_code()
    except (OSError, subprocess.SubprocessError) as exc:
        _LOG.warning("store code was not compared with its commit: %s", exc)
        return
    if changed:
        alarm("start", "this store service started with uncommitted changes in %s and serves them to the whole fleet. %s"
              % (", ".join(changed), park_hint(changed)))
    else:
        _unmark()


def park_hint(files, goal: str = "<goal-id>") -> str:
    return ("Save them and put the files back: bash core/scripts/park-change.sh %s %s ; then start the service again. "
            "Do not commit them to get past a check." % (goal, " ".join(files)))


def main(argv) -> int:
    """`release GOAL` (aspirations-release.sh): one warning when the checkout holds changed store code, and the alarm that stands
    on this box, if any; else nothing."""
    if len(argv) == 2 and argv[0] == "release":
        if os.environ.get("STORAGE_BACKEND", "local").strip().lower() != "own-cloud":
            return 0  # a store on this box alone: no fleet loads this code, and the change may be its owner's
        try:
            changed = changed_store_code()
        except (OSError, subprocess.SubprocessError):
            return 0
        try:
            print(marker_path().read_text(encoding="utf-8").strip(), file=sys.stderr)
        except OSError:
            pass  # no alarm stands on this box
        if changed:
            print("[aspirations-release] WARN: %s changed and not committed here. A store service that starts on this box "
                  "loads it for the whole fleet. %s" % (", ".join(changed), park_hint(changed, argv[1])), file=sys.stderr)
        return 0
    print("usage: _composite_layout_guard.py release <goal-id>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
