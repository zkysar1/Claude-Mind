""": one busy _tree.lock must not kill utilization-feedback.py.

THE DEFECT. update_tree_nodes wrote _tree.yaml through locked_modify_yaml unguarded. acquire_lock
gives up after 10 s, so a busy lock raised TimeoutError out of main(): the run died before the
supplementary counters were written, utilization_pending stayed true, and the Phase 4.26 gate
refused state-update.

WHAT THESE PIN (g-378-18757). The tree write is retried (a lock that frees up lands the counters). A lock held
past the last try stops the run with a named reason and nothing recorded, so the gate keeps
refusing and a re-run records everything once. A timeout after the write started is not retried,
because that write may have landed (guard-7050).
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _fileops  # noqa: E402

GOAL = "g-001-01"
NODE = "node-a"
RB = "rb-001"


@pytest.fixture
def ufb(tmp_path, monkeypatch):
    """The script is hyphenated, so import it by path, pointed at a tmp tree and manifest."""
    spec = importlib.util.spec_from_file_location(
        "ufb_tree_lock_under_test", SCRIPTS / "utilization-feedback.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    tree = tmp_path / "knowledge" / "tree" / "_tree.yaml"
    tree.parent.mkdir(parents=True)
    tree.write_text(yaml.safe_dump({"nodes": {NODE: {}}}), encoding="utf-8")
    session = tmp_path / "retrieval-session.json"
    session.write_text(json.dumps({
        "goal_id": GOAL, "utilization_pending": True, "schema_version": 3,
        "tree_nodes_loaded": [NODE],
        "supplementary_items": [{"id": RB, "type": "reasoning_bank"}],
    }), encoding="utf-8")

    mod.recorded = []
    monkeypatch.setattr(mod, "TREE_PATH", tree)
    monkeypatch.setattr(mod, "SESSION_PATH", session)
    monkeypatch.setattr(mod, "TREE_LOCK_RETRY_WAITS_SECONDS", (0, 0, 0))
    monkeypatch.setattr(mod, "infer_feedback", lambda s, confidence: ({NODE, RB}, set(), set(), {}))
    monkeypatch.setattr(mod, "increment_supplementary",
                        lambda item_id, item_type, field: mod.recorded.append((item_id, field)))
    monkeypatch.setattr(mod, "_flush_experience_spool", lambda: None)
    monkeypatch.setattr(sys, "argv", ["utilization-feedback.py", "--goal", GOAL, "--infer"])
    return mod


def _pending(mod):
    return json.loads(mod.SESSION_PATH.read_text(encoding="utf-8"))["utilization_pending"]


def _node(mod):
    return yaml.safe_load(mod.TREE_PATH.read_text(encoding="utf-8"))["nodes"][NODE]


def test_a_busy_lock_is_retried_and_the_run_completes(ufb, monkeypatch, capsys):
    """The counters land after a bounded retry (nothing is spooled)."""
    real = _fileops.acquire_lock
    tree_lock_tries = []

    def busy_twice(lock_path, **kwargs):
        if Path(lock_path).name == "_tree.lock":
            tree_lock_tries.append(lock_path)
            if len(tree_lock_tries) <= 2:
                raise TimeoutError(f"Could not acquire lock: {lock_path}")
        return real(lock_path, **kwargs)

    monkeypatch.setattr(_fileops, "acquire_lock", busy_twice)
    ufb.main()

    assert len(tree_lock_tries) == 3
    assert ufb.recorded == [(RB, "times_inferred_helpful")]
    assert _node(ufb)["times_inferred_helpful"] == 1
    assert _pending(ufb) is False
    assert "retrying" in capsys.readouterr().err


def test_a_lock_held_past_the_last_try_leaves_the_run_pending(ufb, monkeypatch, capsys):
    """A real held lock file; only acquire_lock's 10 s wait is shortened."""
    ufb.TREE_PATH.with_suffix(".lock").write_text("held elsewhere", encoding="utf-8")
    real = _fileops.acquire_lock
    monkeypatch.setattr(
        _fileops, "acquire_lock",
        lambda path, timeout=10, stale_seconds=30: real(path, timeout=0.2,
                                                        stale_seconds=stale_seconds))
    before = ufb.TREE_PATH.read_bytes()

    with pytest.raises(SystemExit) as stopped:
        ufb.main()

    assert stopped.value.code == 6
    assert _pending(ufb) is True
    assert ufb.recorded == []
    assert ufb.TREE_PATH.read_bytes() == before
    err = capsys.readouterr().err
    assert "manifest is unchanged" in err and "Could not acquire lock" in err


def test_a_timeout_after_the_write_started_is_not_retried(ufb, monkeypatch):
    """A retry here could count twice: the first write may have landed."""
    writes = []

    def write_then_time_out(path, modifier_fn, **kwargs):
        writes.append(modifier_fn(yaml.safe_load(path.read_text(encoding="utf-8"))))
        raise TimeoutError("read timed out after the write was sent")

    monkeypatch.setattr(_fileops, "locked_modify_yaml", write_then_time_out)

    with pytest.raises(SystemExit) as stopped:
        ufb.main()

    assert stopped.value.code == 6
    assert len(writes) == 1
    assert _pending(ufb) is True
