"""Per-entry stage/lane wall ring pins ().

WHAT THESE PIN, AND WHY EACH ONE EXISTS

The precheck batteries' per-iteration stage and lane walls were persisted
NOWHERE: the saved entry report and the meter state each held ONLY the newest
iteration, so a cap-margin reading was a race for the newest file, not a read.
iteration-open now appends ONE bounded row per entry to
$AGENT_DIR/session/precheck-stage-wall-ring.jsonl. The pins below target the
three failure modes of that writer:

  * a row that does not carry what a margin reading needs (checked_at, per-stage
    rc/ms, the lane wall WITH ITS SOURCE, the cleared count, the stated bound)
    is a row no reader can use -- outcome 1;
  * an unbounded file IS the original defect re-formed (a ring that grows is a
    log, and a log is a race for the newest line again) -- outcome 3, the bound
    is stated in the writer as RING_MAX_ROWS and enforced on every append;
  * a lane wall that silently renders as a stage sum when the meter DID write
    admission stamps (or the reverse) misattributes the wall -- the source is
    a field, never inferred (guard-4093: a source that says "not measured" is
    never a zero);
  * an UNBOUND agent dir must write no ring and raise nothing (fail-open: the
    entry is the product, the ring is the history).

Hermetic: MIND_AGENT_DIR points at tmp_path (the same seam _meter_state_path
uses), BODY_ROLE=worker so no agent-wide meter write is attempted, and the
runner is injected so no test shells out.

Run: STORAGE_BACKEND=local python3 -m pytest core/scripts/tests/test_precheck_stage_wall_ring.py -q
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

_spec = importlib.util.spec_from_file_location(
    "iteration_open_ring", SCRIPTS / "iteration-open.py"
)
io_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(io_mod)

RING_NAME = "precheck-stage-wall-ring.jsonl"

TABLE = """
| Phase | Sweep name (for `meter check`) | Tier | Invocation (exact) |
|---|---|---|---|
| 0-pre | tree-debt-gate | always-run | dispatched by battery |
| 0.5.0 | precheck-eval | medium | `bash e.sh run-all` |
| 0.5b.6 | parent-supersession-sweep | deferrable | `bash q.sh sweep --apply` |
"""


@pytest.fixture()
def table(tmp_path):
    p = tmp_path / "SKILL.md"
    p.write_text(TABLE, encoding="utf-8")
    return str(p)


@pytest.fixture()
def agent_dir(tmp_path, monkeypatch):
    """The ring seam: MIND_AGENT_DIR is read at call time by _ring_path(), and
    BODY_ROLE=worker keeps run() off the agent-wide meter write."""
    monkeypatch.setenv("MIND_AGENT_DIR", str(tmp_path))
    monkeypatch.setenv("BODY_ROLE", "worker")
    return tmp_path


def make_runner(responses=None, record=None):
    """(argv, timeout) -> (rc, stdout, elapsed_ms, err); clean empty defaults."""
    responses = responses or {}

    def runner(argv, timeout):
        if record is not None:
            record.append(list(argv))
        if argv[0] == "goal-selector.sh":
            rc, out, err = responses.get(argv[0], (0, "[]", None))
        else:
            rc, out, err = responses.get(
                argv[0], (0, json.dumps({"findings": [], "blind": []}), None))
        return rc, out, 5, err
    return runner


def ring_rows(agent_dir):
    p = agent_dir / "session" / RING_NAME
    if not p.exists():
        return []
    return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines()
            if ln.strip()]


# --- outcome 1: one row per entry, carrying what a margin reading needs -----

def test_one_entry_writes_one_ring_row(agent_dir, table):
    io_mod.run(runner=make_runner(), md_path=table)
    rows = ring_rows(agent_dir)
    assert len(rows) == 1, "one iteration-open entry -> exactly one ring row"


def test_two_entries_append_two_rows(agent_dir, table):
    """The defect this goal names was 'only the newest iteration survives'.
    Two entries must leave TWO rows, oldest first."""
    io_mod.run(runner=make_runner(), md_path=table)
    first = ring_rows(agent_dir)
    io_mod.run(runner=make_runner(), md_path=table)
    rows = ring_rows(agent_dir)
    assert len(rows) == 2, "the ring is a history, not a newest-only file"
    assert rows[0] == first[0], "the older row is preserved, not rewritten"


def test_ring_row_carries_the_margin_reading_fields(agent_dir, table):
    io_mod.run(runner=make_runner(), md_path=table)
    row = ring_rows(agent_dir)[0]
    assert set(row) == {
        "checked_at", "mode", "stages", "lane_wall_ms", "lane_wall_source",
        "lane_admissions", "cleared", "bound",
    }
    assert row["checked_at"], "the entry timestamp is the ring's primary key"
    assert row["mode"] in ("apply", "dry_run")
    assert isinstance(row["stages"], list) and row["stages"], \
        "per-stage rc/ms is the point of the ring"
    for s in row["stages"]:
        assert {"key", "rc", "elapsed_ms"} <= set(s)
    assert row["lane_wall_source"] in (
        "meter-admission-stamps", "stage-elapsed-sum", "not-measured")
    assert row["bound"] == io_mod.RING_MAX_ROWS, \
        "the bound is STATED on the row, not implicit in the file length"


# --- outcome 3: the bound is enforced, not aspirational ----------------------

def test_ring_never_grows_past_the_stated_bound(tmp_path, monkeypatch):
    monkeypatch.setenv("MIND_AGENT_DIR", str(tmp_path))
    ring = tmp_path / "session" / RING_NAME
    ring.parent.mkdir(parents=True, exist_ok=True)
    # Seed the file OVER the bound with identifiable old rows.
    old = [{"checked_at": "old-%d" % i, "mode": "dry_run", "stages": []}
           for i in range(io_mod.RING_MAX_ROWS + 17)]
    ring.write_text("".join(json.dumps(r) + "\n" for r in old),
                     encoding="utf-8")
    report = {
        "checked_at": "2026-12-21T00:00:00",
        "mode": "dry_run",
        "stages": [{"key": "s", "rc": 0, "elapsed_ms": 5}],
    }
    io_mod._append_ring_row(report)
    rows = ring_rows(tmp_path)
    assert len(rows) == io_mod.RING_MAX_ROWS, \
        "append must rewrite to the bound, never grow past it"
    assert rows[-1]["checked_at"] == "2026-12-21T00:00:00", "newest kept"
    # 217 old + 1 new = 218, keep newest 200 -> drop the first 18: oldest kept is old-18.
    assert rows[0]["checked_at"] == "old-18", "oldest dropped, in order"


def test_corrupt_rows_are_dropped_not_fatal(tmp_path, monkeypatch):
    """A torn line (crash mid-write, manual edit) must not brick the ring."""
    monkeypatch.setenv("MIND_AGENT_DIR", str(tmp_path))
    ring = tmp_path / "session" / RING_NAME
    ring.parent.mkdir(parents=True, exist_ok=True)
    ring.write_text('{"checked_at": "good-1"}\nnot-json{{{\n', encoding="utf-8")
    io_mod._append_ring_row({"checked_at": "good-2", "mode": "dry_run",
                             "stages": []})
    rows = ring_rows(tmp_path)
    assert [r["checked_at"] for r in rows] == ["good-1", "good-2"]


# --- the lane wall's source is a field, never inferred -----------------------

def test_lane_wall_falls_back_to_the_stage_sum_with_its_source(tmp_path, monkeypatch):
    """A worker Body writes no meter state, so the wall is the stage sum -- and
    the row must SAY so, or a reader mistakes a stage sum for a meter wall."""
    monkeypatch.setenv("MIND_AGENT_DIR", str(tmp_path))
    report = {"stages": [{"key": "a", "elapsed_ms": 100},
                         {"key": "b", "elapsed_ms": 250}]}
    wall = io_mod._ring_lane_wall(report, None)
    assert wall["lane_wall_ms"] == 350
    assert wall["lane_wall_source"] == "stage-elapsed-sum"
    assert wall["lane_admissions"] is None


def test_lane_wall_prefers_meter_admission_stamps(tmp_path, monkeypatch):
    """When the meter DID write admission stamps for this run, they are the wall
    -- the stage sum must not shadow them."""
    monkeypatch.setenv("MIND_AGENT_DIR", str(tmp_path))
    state = tmp_path / "session" / "precheck-budget-state.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({
        "sweeps": [
            {"decision": "run", "elapsed_ms": 120},
            {"decision": "drop", "elapsed_ms": 300},
            {"decision": "run"},                      # no elapsed_ms: not admitted
            {"decision": "executed", "elapsed_ms": 999},  # wrong decision: ignored
        ]}), encoding="utf-8")
    report = {"stages": [{"key": "a", "elapsed_ms": 10}]}
    wall = io_mod._ring_lane_wall(report, None)
    assert wall["lane_wall_ms"] == 300, "max admission stamp, not the stage sum"
    assert wall["lane_wall_source"] == "meter-admission-stamps"
    assert wall["lane_admissions"] == 2


def test_unmeasured_wall_is_null_never_zero(tmp_path, monkeypatch):
    """guard-4093: a wall that was not measured is null with source
    'not-measured', never a confident 0."""
    monkeypatch.setenv("MIND_AGENT_DIR", str(tmp_path))
    wall = io_mod._ring_lane_wall({"stages": []}, None)
    assert wall["lane_wall_ms"] is None
    assert wall["lane_wall_source"] == "not-measured"


# --- fail-open: no agent dir, no ring, no abort ------------------------------

def test_unbound_agent_dir_writes_no_ring_and_raises_nothing(tmp_path, monkeypatch):
    import _paths
    monkeypatch.delenv("MIND_AGENT_DIR", raising=False)
    monkeypatch.setattr(_paths, "AGENT_DIR", None)
    assert io_mod._ring_path() is None
    io_mod._append_ring_row({"checked_at": "x", "mode": "dry_run", "stages": []})
    # Nothing created anywhere under tmp_path:
    assert list(tmp_path.rglob(RING_NAME)) == []


def test_ring_append_failure_does_not_abort_the_entry(tmp_path, monkeypatch, capsys):
    """The entry is the product; the ring is the history. A ring write failure
    prints on stderr and run() still completes."""
    monkeypatch.setenv("MIND_AGENT_DIR", str(tmp_path))
    # Make the ring path a DIRECTORY: every write to it raises.
    bad = tmp_path / "session" / RING_NAME
    bad.mkdir(parents=True)
    tbl = tmp_path / "table.md"
    tbl.write_text(TABLE, encoding="utf-8")
    rc = io_mod.run(runner=make_runner(), md_path=str(tbl))
    assert rc == 0
    assert "ring append failed" in capsys.readouterr().err