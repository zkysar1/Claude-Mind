"""evolution-complete.rewrite_stream — the finalized row must replace the stub
it names, found by revision_id under the appenders' lock.

The stub's line number comes from find_stub, which reads the stream with no
lock, and main() then spends seconds on network calls (monitor registration,
board post, email) before rewrite_stream runs. If store hygiene rotates the
stream by lines in that gap, every line number shifts. Replacing by the stale
line number then overwrites ANOTHER revision's row (lost for good), leaves the
intended stub awaiting_completion, and duplicates the finalized row.

Run: py -3 core/scripts/tests/test_evolution_complete_rewrite_by_id.py
"""
import importlib.util
import json
import sys
import tempfile
import traceback
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))


def load_mod():
    spec = importlib.util.spec_from_file_location(
        "evo_complete_rewrite", SCRIPT_DIR / "evolution-complete.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _write(p, rows):
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n",
                 encoding="utf-8")


def _rows(p):
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()
            if l.strip()]


def _seed(p):
    _write(p, [
        {"revision_id": "r0", "status": "final"},
        {"revision_id": "r1", "status": "final"},
        {"revision_id": "r2", "status": "final"},
        {"revision_id": "r3", "status": "awaiting_completion"},
        {"revision_id": "r4", "status": "final"},
    ])


def test_rotation_between_find_and_rewrite_keeps_every_row():
    m = load_mod()
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "skill-evolution.jsonl"
        _seed(p)
        path, idx, entry = m.find_stub(d, "r3")
        assert (path, idx) == (p, 3), (path, idx)
        # A line-based rotation drops the oldest row while main() is busy.
        _write(p, _rows(p)[1:])
        new_entry = dict(entry, status="final", reasoning="done")
        m.rewrite_stream(path, "r3", new_entry)
        rows = _rows(p)
        assert [r["revision_id"] for r in rows] == ["r1", "r2", "r3", "r4"], rows
        assert [r["status"] for r in rows] == ["final"] * 4, rows
        assert rows[2]["reasoning"] == "done", rows[2]


def test_plain_rewrite_replaces_only_the_stub():
    m = load_mod()
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "rule-evolution.jsonl"
        _seed(p)
        _, _, entry = m.find_stub(d, "r3")
        m.rewrite_stream(p, "r3", dict(entry, status="final"))
        rows = _rows(p)
        assert [r["revision_id"] for r in rows] == ["r0", "r1", "r2", "r3", "r4"]
        assert all(r["status"] == "final" for r in rows), rows


def test_stub_gone_or_no_longer_awaiting_is_refused_and_file_untouched():
    m = load_mod()
    for mutate in (
        lambda rows: [r for r in rows if r["revision_id"] != "r3"],
        lambda rows: [dict(r, status="expired") if r["revision_id"] == "r3"
                      else r for r in rows],
    ):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "self-evolution.jsonl"
            _seed(p)
            _, _, entry = m.find_stub(d, "r3")
            _write(p, mutate(_rows(p)))
            before = p.read_text(encoding="utf-8")
            try:
                m.rewrite_stream(p, "r3", dict(entry, status="final"))
            except m.StubMovedError:
                pass
            else:
                raise AssertionError("rewrite of a missing stub must refuse")
            assert p.read_text(encoding="utf-8") == before


if __name__ == "__main__":
    failed = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception:
                failed += 1
                print(f"FAIL {name}")
                traceback.print_exc()
    sys.exit(1 if failed else 0)
