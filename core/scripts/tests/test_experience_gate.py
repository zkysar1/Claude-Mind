"""Tests for experience-gate.py (learning-gate Phase 9.5-exp). Injected runner and a
tmp experience dir: no live store, no live agent dir."""
import importlib.util
import json
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("eg", HERE.parent / "experience-gate.py")
eg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(eg)

NOW = datetime(2026, 12, 19, 12, 0, 0)


class Store:
    def __init__(self, read=(0, "[]", ""), add=(0, "{}", "")):
        self.read, self.add = read, add
        self.calls, self.added = [], []

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script,) + args)
        if script == "experience-read.sh":
            return self.read
        self.added.append(json.loads(stdin))
        return self.add


def go(store, tmp_path, **kw):
    return eg.gate("g-1-01", "Fix retry", "infra", "retry now bounded", run=store,
                   exp_dir=tmp_path, now=NOW, **kw)


def test_routine_outcome_reads_nothing(tmp_path):
    s = Store()
    assert go(s, tmp_path, outcome_class="routine")["verdict"] == "skipped"
    assert s.calls == []


def test_a_record_in_the_store_passes_without_writing(tmp_path):
    s = Store(read=(0, json.dumps([{"id": "exp-g-1-01-x-20261219"}]), ""))
    r = go(s, tmp_path)
    assert r["verdict"] == "pass" and r["experience_id"] == "exp-g-1-01-x-20261219"
    assert s.added == [] and list(tmp_path.iterdir()) == []


def test_an_empty_array_writes_the_recovery_md_and_record(tmp_path):
    s = Store()
    r = go(s, tmp_path)
    assert r["verdict"] == "recovered" and r["experience_id"] == "exp-g-1-01-recovery"
    md = tmp_path / "exp-g-1-01-recovery.md"
    assert "Goal: Fix retry" in md.read_text() and "Phase 4.25 was skipped" in md.read_text()
    (rec,) = s.added
    assert rec["id"] == "exp-g-1-01-recovery" and rec["goal_id"] == "g-1-01"
    assert rec["type"] == "goal_execution" and rec["category"] == "infra"
    assert rec["summary"] == "Recovery: Fix retry — retry now bounded"
    assert rec["created"] == "2026-12-19T12:00:00"
    assert rec["tree_nodes_related"] == [] and rec["verbatim_anchors"] == []
    assert rec["content_path"].endswith("exp-g-1-01-recovery.md")


def test_rc_zero_alone_is_not_a_pass(tmp_path):
    # A miss also exits 0; only the parsed array decides.
    assert go(Store(read=(0, "[]\n", "")), tmp_path)["verdict"] == "recovered"


def test_unparseable_or_failed_read_writes_nothing(tmp_path):
    for read in [(1, "", "daemon down"), (0, "", ""), (0, '{"error": "x"}', "")]:
        s = Store(read=read)
        assert go(s, tmp_path)["verdict"] == "read_failed"
        assert s.added == []
    assert list(tmp_path.iterdir()) == []


def test_worker_without_the_claim_is_its_own_verdict(tmp_path):
    for add in [(3, "", "REFUSED rc=3"), (0, '{"error": "no_claim"}', "")]:
        r = go(Store(add=add), tmp_path)
        assert r["verdict"] == "recovery_refused" and "claim" in r["detail"]


def test_other_add_failures_are_refused_not_recovered(tmp_path):
    r = go(Store(add=(1, "", "409 conflict")), tmp_path)
    assert r["verdict"] == "recovery_refused" and "rc=1" in r["detail"]


def test_main_prints_one_verdict(capsys, tmp_path, monkeypatch):
    monkeypatch.setattr(eg, "_experience_dir", lambda: tmp_path)
    rc = eg.main(["--goal", "g-1-01", "--title", "T", "--category", "c", "--summary", "s"],
                 run=Store(read=(0, '[{"id": "e"}]', "")))
    assert rc == 0 and json.loads(capsys.readouterr().out)["verdict"] == "pass"
