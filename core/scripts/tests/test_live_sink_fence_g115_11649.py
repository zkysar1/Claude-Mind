"""A pytest run never writes its observability rows into the live stores ().

Telemetry and audit-log appends report on the LIVE stores. A test that reaches one with the live
directory as its destination leaves a row for a file no production process saved. Measured on one
box on 2026-11-24, before the fence: 14,185 of 21,513 rows of history-save-telemetry.jsonl, 551 of
553 of write-queue-telemetry.jsonl, 333 of 333 of handoff-yaml-build-log.jsonl, 604 of 717 of
verify-check-eval-log.jsonl (rows in same-second bursts of 5 to 11), and test-shaped goal ids in
description-length-telemetry.jsonl (g-001-50 42 times, not-an-id 3 times).

_fileops.live_sink_under_pytest(dest) is the one fence: True when this is a pytest process and
``dest`` is outside the system temp dir. Four writers ask it before they append. A test that points
the destination at a temp dir keeps its rows, which is how every test that asserts on a row already
works, so none of them needs an opt-in.

Pinned here, one writer at a time and through the REAL writer (a helper nobody calls is a no-op under
a passing suite, rb-5493):
  * the helper: live only under pytest and only outside the temp dir; the temp dir and anything in it
    are not live; a destination it cannot resolve is not live;
  * each of the four writers writes nothing to a live destination and still writes its row to a temp
    one (the second half is what gives "nothing" a meaning, guard-4166);
  * a script a test runs as a child is fenced the same way, and outside pytest nothing is fenced.

"Live" in these tests is made, not found: the system temp dir is moved to a sibling directory for the
test, so a directory under tmp_path that is not inside it reads as live. Nothing here touches the real
meta or world.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1]
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import _fileops  # noqa: E402
import _paths  # noqa: E402
import _write_queue  # noqa: E402
from gates import description_length  # noqa: E402

IN_TEST = "test_live_sink_fence_g115_11649.py::probe (call)"


@pytest.fixture
def places(tmp_path, monkeypatch):
    """(live, temp_root, inside): ``live`` reads as a live directory, ``inside`` as a temp one.

    The system temp dir is moved to a sibling of ``live`` for the test, so ``live`` is outside it and
    ``inside`` is in it. PYTEST_CURRENT_TEST is set by hand too, though pytest sets it already.
    """
    temp_root = tmp_path / "the-system-temp-dir"
    inside = temp_root / "meta"
    live = tmp_path / "live"
    inside.mkdir(parents=True)
    live.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(temp_root))
    monkeypatch.setenv("PYTEST_CURRENT_TEST", IN_TEST)
    # Other test files delete _fileops and _paths from sys.modules, re-import them against a sandbox
    # and leave the new modules there. _write_queue._telemetry and description_length.evaluate import
    # both lazily, at call time, so they must see the modules this file patches.
    monkeypatch.setitem(sys.modules, "_paths", _paths)
    monkeypatch.setitem(sys.modules, "_fileops", _fileops)
    return live, temp_root, inside


def lines(path):
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def rows(path):
    return [json.loads(x) for x in lines(path)]


# --- the helper -------------------------------------------------------------------------------


def test_the_helper_fences_a_destination_outside_the_temp_dir(places):
    live, _, _ = places
    assert _fileops.live_sink_under_pytest(live) is True
    assert _fileops.live_sink_under_pytest(str(live)) is True  # a str is as good as a Path
    assert _fileops.live_sink_under_pytest(live / "not" / "made" / "yet") is True


def test_the_helper_leaves_the_temp_dir_and_everything_in_it_alone(places):
    _, temp_root, inside = places
    assert _fileops.live_sink_under_pytest(inside) is False
    assert _fileops.live_sink_under_pytest(inside / "deeper" / "still") is False
    assert _fileops.live_sink_under_pytest(temp_root) is False  # the temp dir is a temp dir


def test_the_helper_fences_nothing_outside_pytest(places, monkeypatch):
    live, _, _ = places
    monkeypatch.delenv("PYTEST_CURRENT_TEST")
    assert _fileops.live_sink_under_pytest(live) is False


def test_the_helper_reads_a_destination_it_cannot_resolve_as_not_live(places):
    assert _fileops.live_sink_under_pytest("bad\0path") is False
    assert _fileops.live_sink_under_pytest(None) is False


# --- history-save telemetry (meta) --------------------------------------------------------------


def save_one(base, meta, monkeypatch):
    """One real history save of a file in a temp world, with ``meta`` as the telemetry destination."""
    base.mkdir(exist_ok=True)
    monkeypatch.setattr(_fileops, "META_DIR", meta)
    for var in ("FILEOPS_HISTORY_DEFER", "FILEOPS_HISTORY_USE_NEW_STORE", "FILEOPS_HISTORY_KEEP_LEGACY_WRITES"):
        monkeypatch.delenv(var, raising=False)
    store = base / "store.jsonl"
    store.write_text('{"id": "a"}\n', encoding="utf-8")
    _fileops.save_history(store, base, "tester", "probe")


def test_a_history_save_in_a_test_leaves_no_row_in_a_live_meta(places, monkeypatch, tmp_path):
    live, _, _ = places
    save_one(tmp_path / "world", live, monkeypatch)
    assert lines(live / "history-save-telemetry.jsonl") == []


def test_a_history_save_in_a_test_keeps_its_row_in_a_temp_meta(places, monkeypatch, tmp_path):
    _, _, inside = places
    save_one(tmp_path / "world", inside, monkeypatch)
    (row,) = rows(inside / "history-save-telemetry.jsonl")
    assert row["ok"] is True and row["agent"] == "tester" and row["file"].endswith("store.jsonl")


# --- write-queue telemetry (meta) ---------------------------------------------------------------


def test_a_write_queue_event_in_a_test_leaves_no_row_in_a_live_meta(places, monkeypatch):
    live, _, _ = places
    monkeypatch.setattr(_paths, "META_DIR", live)
    _write_queue._telemetry("probe", "some/key")
    assert lines(live / "write-queue-telemetry.jsonl") == []


def test_a_write_queue_event_in_a_test_keeps_its_row_in_a_temp_meta(places, monkeypatch):
    _, _, inside = places
    monkeypatch.setattr(_paths, "META_DIR", inside)
    _write_queue._telemetry("probe", "some/key")
    (row,) = rows(inside / "write-queue-telemetry.jsonl")
    assert row["kind"] == "probe" and row["path"] == "some/key"


# --- script-decision audit logs (world) -----------------------------------------------------------


def test_a_script_decision_in_a_test_leaves_nothing_in_a_live_world(places, monkeypatch):
    live, _, _ = places
    monkeypatch.setattr(_fileops, "WORLD_DIR", live)
    _fileops.log_script_decision("fence-probe", {"decision": "kept"})
    assert list(live.iterdir()) == []  # no log line, and no lock file either


def test_a_script_decision_in_a_test_keeps_its_row_in_a_temp_world(places, monkeypatch):
    _, _, inside = places
    monkeypatch.setattr(_fileops, "WORLD_DIR", inside)
    _fileops.log_script_decision("fence-probe", {"decision": "kept"})
    (row,) = rows(inside / "fence-probe-log.jsonl")
    assert row["decision"] == "kept" and "timestamp" in row


# --- description-length telemetry (meta) -----------------------------------------------------------

SHORT = {"id": "g-001-50", "description": "too short"}


def test_a_short_description_in_a_test_leaves_no_row_in_a_live_meta(places):
    live, _, _ = places
    out = description_length.evaluate(dict(SHORT), source="world", meta_dir=live)
    assert out["warned"] is True and out["telemetry_written"] is False
    assert lines(live / "description-length-telemetry.jsonl") == []


def test_a_short_description_in_a_test_keeps_its_row_in_a_temp_meta(places):
    _, _, inside = places
    out = description_length.evaluate(dict(SHORT), source="world", meta_dir=inside)
    assert out["warned"] is True and out["telemetry_written"] is True
    (row,) = rows(inside / "description-length-telemetry.jsonl")
    assert row["goal_id"] == "g-001-50" and row["decision"] == "warn"


# --- a script a test runs as a child --------------------------------------------------------------

CHILD = """
import sys
sys.path.insert(0, {scripts!r})
import _fileops
_fileops._record_history_save_telemetry("/probe/store.jsonl", "/probe", "child",
    ok=True, encoding="full", size_bytes=1, chain_length=0, error=None)
"""


def run_child(meta, temp_root, under_pytest):
    """The real writer in a fresh interpreter whose meta dir and temp dir are the ones given."""
    env = dict(os.environ, MIND_META=str(meta), TMPDIR=str(temp_root), STORAGE_BACKEND="local")
    env.pop("PYTEST_CURRENT_TEST", None)
    if under_pytest:
        env["PYTEST_CURRENT_TEST"] = IN_TEST
    done = subprocess.run([sys.executable, "-c", CHILD.format(scripts=str(_SCRIPTS))],
                          env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-800:]


def test_a_child_a_test_runs_leaves_no_row_in_a_live_meta(places):
    live, temp_root, _ = places
    run_child(live, temp_root, under_pytest=True)
    assert lines(live / "history-save-telemetry.jsonl") == []


def test_a_child_a_test_runs_keeps_its_row_in_a_temp_meta(places):
    _, temp_root, inside = places
    run_child(inside, temp_root, under_pytest=True)
    (row,) = rows(inside / "history-save-telemetry.jsonl")
    assert row["agent"] == "child" and row["file"] == "/probe/store.jsonl"


def test_a_child_outside_pytest_still_writes_to_a_live_meta(places):
    live, temp_root, _ = places
    run_child(live, temp_root, under_pytest=False)
    (row,) = rows(live / "history-save-telemetry.jsonl")
    assert row["agent"] == "child"
