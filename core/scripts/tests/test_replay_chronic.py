"""replay-chronic: /replay Step 3.6's candidate filter and marker write.

select() is pure. mark() takes the run function, and no test reaches the store.
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "replay-chronic.py"
CMD_SH = SCRIPTS / "replay-chronic.sh"
SKILL = REPO / ".claude" / "skills" / "replay" / "SKILL.md"

spec = importlib.util.spec_from_file_location("replay_chronic", CMD_PY)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def rec(i, outcome="CORRECTED", rc=3, **rm):
    md = {"replay_count": rc}
    md.update(rm)
    return {"id": "2026-01-0%d_h%d" % (i, i), "category": "c", "title": "t%d" % i,
            "outcome": outcome, "replay_metadata": md}


def test_select_coerces_string_counts_and_filters():
    pool = [rec(1, rc="4"), rec(2, rc=2), rec(3, outcome="CONFIRMED", rc=5),
            rec(4, rc=3, encoded_via_chronic=True), rec(5, rc=" 3 "), rec(6, rc="n/a")]
    out = m.select(pool)
    assert [c["id"] for c in out["candidates"]] == ["2026-01-01_h1", "2026-01-05_h5"]
    assert out["candidates"][0]["replay_count"] == 4
    assert out["unreadable_replay_count"] == [{"id": "2026-01-06_h6", "replay_count": "n/a"}]
    assert out["counts"] == {"pool": 6, "corrected": 5, "already_encoded": 1, "chronic_to_encode": 2}


def test_select_accepts_a_wrapped_pool_and_no_metadata():
    out = m.select({"records": [{"id": "x", "outcome": "CORRECTED"}, rec(1, rc=9)]})
    assert [c["id"] for c in out["candidates"]] == ["2026-01-01_h1"]


class Store:
    def __init__(self, record, drop_flag=False, drop_key=None):
        self.record, self.drop_flag, self.drop_key, self.writes = record, drop_flag, drop_key, []

    def __call__(self, script, *args, stdin=None):
        if script == "pipeline-read.sh":
            return [self.record] if self.record and args[1] == self.record["id"] else []
        assert script == "pipeline-update-field.sh" and args[1:] == ("replay_metadata", "--value-stdin")
        value = json.loads(stdin)
        self.writes.append(value)
        if self.drop_flag:
            value = {k: v for k, v in value.items() if k != "encoded_via_chronic"}
        if self.drop_key:
            value = {k: v for k, v in value.items() if k != self.drop_key}
        return dict(self.record, replay_metadata=value)


def test_mark_writes_the_whole_object_with_the_flag():
    r = rec(1, rc="4", last_replayed="2026-12-01")
    store = Store(r)
    rc, out = m.mark(r["id"], store)
    assert rc == 0 and out == {"id": r["id"], "result": "marked"}
    assert store.writes == [{"replay_count": "4", "last_replayed": "2026-12-01", "encoded_via_chronic": True}]


def test_mark_refuses_when_the_flag_does_not_read_back_and_reports_lost_keys():
    r = rec(1)
    rc, out = m.mark(r["id"], Store(r, drop_flag=True))
    assert rc == 1 and "without the flag" in out["why"]
    rc, out = m.mark(r["id"], Store(r, drop_key="replay_count"))
    assert rc == 0 and out["keys_missing_after_write"] == ["replay_count"]


def test_mark_missing_record_and_already_marked():
    assert m.mark("nope", Store(rec(1)))[0] == 1
    r = rec(1, encoded_via_chronic=True)
    store = Store(r)
    assert m.mark(r["id"], store) == (0, {"id": r["id"], "result": "already marked"})
    assert store.writes == []


def test_main_candidates_from_a_pool_file(tmp_path, capsys):
    f = tmp_path / "pool.json"
    f.write_text(json.dumps([rec(1, rc=5)]), encoding="utf-8")
    assert m.main(["candidates", "--pool", str(f)]) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["chronic_to_encode"] == 1
    assert m.main(["candidates", "--pool", str(tmp_path / "missing.json")]) == 2


def test_store_error_exits_3(monkeypatch, capsys):
    def boom(*a, **k):
        raise m.StoreError("rc=1")
    monkeypatch.setattr(m, "_run", boom)
    assert m.main(["mark", "x"]) == 3
    assert m.main(["candidates"]) == 3


def test_wrapper_runs_help():
    proc = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "candidates" in proc.stdout


def test_skill_step_3_6_calls_the_script():
    text = SKILL.read_text(encoding="utf-8")
    step = text[text.index("## Step 3.6"):text.index("## Step 4:")]
    assert "bash core/scripts/replay-chronic.sh candidates" in step
    assert "bash core/scripts/replay-chronic.sh mark" in step
