"""Writers of one read tracker take turns and never empty it (context_reads.py; , rb-101380).

Every Read starts its own recorder process, and one message of parallel Reads starts them at the same moment. Two recorders that
both found no tracker each wrote a whole new one, and a writer dropping a stale entry wrote back only the lines it had read, so
another process's entry was gone. The first four tests start real processes that wait for one moment and then call the engine,
and count what the tracker or its stamps file holds afterwards. The others need no second process.
"""
import builtins
import errno
import io
import os
import subprocess
import sys
import time
from pathlib import Path

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
sys.path.insert(0, str(SCRIPTS))
import context_reads as engine  # noqa: E402

SID = "0f0e0d0c-1111-4222-8333-444455556666"
HEADER = [engine.SESSION_HEADER_PREFIX + SID]
PROCESSES = 8
WRITER = r'''
import os, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import context_reads as engine
root, sid, go, call = Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4]), sys.argv[5]
scope = engine.Scope(root, root / "world", root / "agents" / "a1", "a1", ())
Path("%s.%d" % (go, os.getpid())).write_text("", encoding="utf-8")      # loaded, and saying so
while True:
    try:
        at = float(go.read_text(encoding="utf-8"))
        break
    except (OSError, ValueError):       # not there yet, or on its way in: for that moment Windows refuses the open
        time.sleep(0.002)
while True:
    left = at - time.time()
    if left <= 0:
        break
    if left > 0.05:
        time.sleep(left - 0.05)
for path in sys.argv[6:]:
    if call == "invalidate":
        engine.run_invalidate(scope, path, session_id=sid)
    else:
        engine.run_record(scope, path, session_id=sid, partial=(call == "partial"))
'''


def _scope(root):
    return engine.Scope(root, root / "world", root / "agents" / "a1", "a1", ())


def _root(tmp_path, name):
    root = tmp_path / name
    (root / "agents" / "a1" / "sessions" / SID).mkdir(parents=True)
    return root


def _docs(root, count):
    return [root / "core" / "config" / "conventions" / ("f%d.md" % n) for n in range(count)]


def _names(paths):
    return sorted(engine.normalize_path(str(path)) for path in paths)


def _together(root, jobs):
    """One process for each (call, paths) job, all let go at one moment, and that moment is set only when every one of them has
    loaded the engine and said so: a box too busy to start them in time still makes them meet. Returns when every one has ended."""
    go = root / ("go-%d" % time.monotonic_ns())
    started = [subprocess.Popen([sys.executable, "-c", WRITER, str(SCRIPTS), str(root), SID, str(go), call] + [str(p) for p in paths])
               for call, paths in jobs]
    give_up = time.monotonic() + 120
    while len(list(root.glob(go.name + ".*"))) < len(jobs):
        assert time.monotonic() < give_up and all(process.poll() is None for process in started)
        time.sleep(0.01)
    Path(str(go) + "-").write_text(repr(time.time() + 0.3), encoding="utf-8")
    os.replace(str(go) + "-", go)
    assert [process.wait(timeout=120) for process in started] == [0] * len(jobs)


def _held(root):
    """(the header lines, the whole reads, the ranged reads) the tracker holds."""
    full, partial = engine.read_tracker_split(_scope(root), session_id=SID)
    lines = engine.tracker_path(_scope(root), SID).read_text(encoding="utf-8").splitlines()
    return [line for line in lines if line.startswith(engine.SESSION_HEADER_PREFIX)], sorted(full), sorted(partial)


def test_recorders_that_start_together_on_no_tracker_each_keep_their_entry(tmp_path):
    for attempt in range(4):
        root = _root(tmp_path, "new%d" % attempt)
        _together(root, [("full", [path]) for path in _docs(root, PROCESSES)])
        assert _held(root) == (HEADER, _names(_docs(root, PROCESSES)), []), attempt


def test_whole_reads_that_start_together_each_replace_their_ranged_entry(tmp_path):
    for attempt in range(3):
        root = _root(tmp_path, "over%d" % attempt)
        docs = _docs(root, PROCESSES)
        for path in docs:
            engine.run_record(_scope(root), str(path), session_id=SID, partial=True)
        assert _held(root) == (HEADER, [], _names(docs))                    # the control: each is held as a ranged read first
        _together(root, [("full", [path]) for path in docs])
        assert _held(root) == (HEADER, _names(docs), []), attempt


def test_an_entry_dropped_while_others_are_added_costs_no_other_entry(tmp_path):
    for attempt in range(3):
        root = _root(tmp_path, "drop%d" % attempt)
        nodes = [root / "world" / "knowledge" / "tree" / ("n%d.md" % n) for n in range(PROCESSES // 2)]
        docs = _docs(root, PROCESSES // 2 + 1)
        for path in nodes + docs[:1]:
            engine.run_record(_scope(root), str(path), session_id=SID)
        assert _held(root) == (HEADER, _names(nodes + docs[:1]), [])        # the control: tree nodes are recorded
        _together(root, [("invalidate", [path]) for path in nodes] + [("full", [path]) for path in docs[1:]])
        assert _held(root) == (HEADER, _names(docs), []), attempt


def test_reads_that_start_together_each_leave_a_stamp(tmp_path):
    """The stamps file is read, changed and written whole, so the recorders take turns at it too ()."""
    root = _root(tmp_path, "stamps")
    docs = _docs(root, PROCESSES * 4)
    docs[0].parent.mkdir(parents=True)
    for path in docs:
        path.write_text(path.name, encoding="utf-8")                        # a file that is not there gets no stamp
    _together(root, [("full", docs[n::PROCESSES]) for n in range(PROCESSES)])
    assert sorted(engine._read_stamps(engine.stamp_path(_scope(root), SID), SID)) == _names(docs)


def test_no_writer_opens_the_tracker_in_a_way_that_empties_it(tmp_path, monkeypatch):
    root = _root(tmp_path, "modes")
    scope, tracker = _scope(root), engine.tracker_path(_scope(root), SID)
    modes, real_open, real_write_text = [], builtins.open, Path.write_text
    real_os_open, real_write_bytes = os.open, Path.write_bytes

    def spy_open(file, mode="r", *args, **keys):
        if Path(str(file)) == tracker:
            modes.append(mode)
        return real_open(file, mode, *args, **keys)

    def spy_write_text(self, *args, **keys):
        if self == tracker:
            modes.append("write_text")
        return real_write_text(self, *args, **keys)

    def spy_os_open(path, flags, *args, **keys):
        if Path(str(path)) == tracker and flags & os.O_TRUNC:
            modes.append("os.open with O_TRUNC, as w does")
        return real_os_open(path, flags, *args, **keys)

    def spy_write_bytes(self, *args, **keys):
        if self == tracker:
            modes.append("write_bytes")
        return real_write_bytes(self, *args, **keys)

    monkeypatch.setattr(builtins, "open", spy_open)
    monkeypatch.setattr(io, "open", spy_open)                               # the open that pathlib calls
    monkeypatch.setattr(os, "open", spy_os_open)
    monkeypatch.setattr(Path, "write_text", spy_write_text)
    monkeypatch.setattr(Path, "write_bytes", spy_write_bytes)
    node, doc = root / "world" / "knowledge" / "tree" / "n.md", _docs(root, 1)[0]
    engine.run_record(scope, str(doc), session_id=SID, partial=True)        # a tracker that did not exist
    engine.run_record(scope, str(node), session_id=SID)                     # a line added
    engine.run_record(scope, str(doc), session_id=SID)                      # a ranged entry replaced by a whole one
    engine.run_invalidate(scope, str(node), session_id=SID)                 # an entry dropped: the new text is shorter than the old
    monkeypatch.undo()
    assert _held(root) == (HEADER, _names([doc]), [])
    assert len(modes) >= 4 and [mode for mode in modes if "w" in mode] == []
    assert os.name == "nt" or tracker.stat().st_mode & 0o111 == 0            # made as a text file, not as a program


def test_a_writer_waits_for_the_one_before_it_and_then_goes_ahead_without_the_lock(tmp_path, monkeypatch):
    root = _root(tmp_path, "wait")
    scope, tracker = _scope(root), engine.tracker_path(_scope(root), SID)
    node, doc = root / "world" / "knowledge" / "tree" / "n.md", _docs(root, 1)[0]
    monkeypatch.setattr(engine, "TRACKER_LOCK_WAIT_S", 0.3)
    waits = []
    with engine._TrackerWriter(tracker) as first:
        assert first.held
        for call, path in ((engine.run_record, doc), (engine.run_record, node), (engine.run_invalidate, node)):
            began = time.monotonic()
            call(scope, str(path), session_id=SID)
            waits.append(time.monotonic() - began)
    assert min(waits) >= 0.3 and _held(root) == (HEADER, _names([doc]), [])  # each of the three writes waited, and then wrote
    with engine._TrackerWriter(tracker) as again:
        assert again.held                                                   # the control: let go, the lock is there to be had


def test_where_no_lock_can_be_had_a_writer_does_not_wait_for_one(tmp_path, monkeypatch):
    root = _root(tmp_path, "nolock")

    def refuse(self, take):
        raise OSError(errno.ENOLCK, "no locks on this file system")

    monkeypatch.setattr(engine._TrackerWriter, "_lock", refuse)
    monkeypatch.setattr(engine, "TRACKER_LOCK_WAIT_S", 30.0)
    began = time.monotonic()
    engine.run_record(_scope(root), str(_docs(root, 1)[0]), session_id=SID)
    assert time.monotonic() - began < 10 and _held(root) == (HEADER, _names(_docs(root, 1)), [])


def test_a_look_at_the_tracker_while_an_entry_is_dropped_finds_whole_lines_only(tmp_path, monkeypatch):
    root = _root(tmp_path, "cut")
    scope, tracker = _scope(root), engine.tracker_path(_scope(root), SID)
    node, docs = root / "world" / "knowledge" / "tree" / "n.md", _docs(root, 2)
    for path in (docs[0], node, docs[1]):                                   # the entry to drop is shorter than the one after it,
        engine.run_record(scope, str(path), session_id=SID)                 # so what the new text does not cover is a piece of a line
    looks, real_open = [], builtins.open

    class Looking:
        """The tracker as its writer holds it, with one look at what a reader finds each time the writer is about to cut it off."""

        def __init__(self, held):
            self.held = held

        def __getattr__(self, name):
            return getattr(self.held, name)

        def __enter__(self):
            self.held.__enter__()
            return self

        def __exit__(self, *exc):
            return self.held.__exit__(*exc)

        def truncate(self, *where):
            self.held.flush()
            looks.append(engine.read_tracker_split(scope, session_id=SID))
            return self.held.truncate(*where)

    def spy_open(file, mode="r", *args, **keys):
        held = real_open(file, mode, *args, **keys)
        return Looking(held) if Path(str(file)) == tracker and "+" in mode else held

    monkeypatch.setattr(builtins, "open", spy_open)
    engine.run_invalidate(scope, str(node), session_id=SID)
    monkeypatch.undo()
    assert looks == [(set(_names(docs)), set())]
    assert tracker.read_bytes() == ("\n".join(HEADER + _names(docs)) + "\n").replace("\n", os.linesep).encode("utf-8")


def test_a_writer_that_waits_keeps_the_tracker_closed(tmp_path, monkeypatch):
    root = _root(tmp_path, "closed")
    tracker = engine.tracker_path(_scope(root), SID)
    waiting, open_while_asleep, real_sleep = engine._TrackerWriter(tracker), [], time.sleep

    def sleep(seconds):
        open_while_asleep.append(waiting.fd)
        real_sleep(seconds)

    with engine._TrackerWriter(tracker) as holder:
        assert holder.held
        held_open = holder.fd
        monkeypatch.setattr(engine, "TRACKER_LOCK_WAIT_S", 0.2)
        monkeypatch.setattr(time, "sleep", sleep)
        with waiting:
            monkeypatch.undo()
            assert (waiting.held, waiting.fd) == (False, None)                # it went ahead without the lock, the file closed
    assert len(open_while_asleep) >= 3 and set(open_while_asleep) == {None}
    try:
        os.fstat(held_open)
    except OSError:
        held_open = None                                                    # the one that held the lock closed the file on its way out
    assert (holder.fd, held_open) == (None, None)


def test_a_record_behind_a_writer_that_never_lets_go_is_through_in_about_a_second(tmp_path):
    root = _root(tmp_path, "stuck")
    scope, tracker, doc = _scope(root), engine.tracker_path(_scope(root), SID), _docs(root, 1)[0]
    engine.run_record(scope, str(doc), session_id=SID, partial=True)
    with engine._TrackerWriter(tracker) as holder:
        assert holder.held
        began = time.monotonic()
        engine.run_record(scope, str(doc), session_id=SID)                  # a whole read over a ranged one asks for the lock twice
        took = time.monotonic() - began
    assert 0.9 < took < 2.0, took                                           # well inside the five seconds its hook is given
    assert _held(root) == (HEADER, _names([doc]), [])
