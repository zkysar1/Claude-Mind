"""spark-capture-batch: the worker spark replay's bounded batch, chosen and drained in code.

Every test injects the wrapper runner, so none calls the daemon or writes a store.
"""
import importlib.util
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "spark-capture-batch.py"
CMD_SH = SCRIPTS / "spark-capture-batch.sh"
SKILL = REPO / ".claude" / "skills" / "aspirations-spark" / "SKILL.md"
DIGEST = REPO / "core" / "config" / "spark-worker-replay-digest.md"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


m = _load("spark_capture_batch", CMD_PY)
dedup = _load("spark_fire_dedup", SCRIPTS / "spark-fire-dedup.py")


def e(goal, ts, key="goal_id", obs="o"):
    d = {"observation": obs, "_item_ts": ts}
    if goal is not None:
        d[key] = goal
    return d


class Fake:
    def __init__(self, slot=None, read_rc=0, diary_rc=0, verdict=None, raw=None):
        self.calls, self.slot, self.read_rc, self.diary_rc = [], slot, read_rc, diary_rc
        self.verdict, self.raw = verdict, raw
        self.out = None  # set by tests that check the file exists at FIRED time
        self.file_at_diary = None

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script, args, stdin))
        if script == "wm-read.sh":
            if self.read_rc:
                return self.read_rc, "", "daemon down"
            return 0, self.raw if self.raw is not None else json.dumps(self.slot), ""
        if script == "execution-diary.sh":
            if self.out is not None:
                self.file_at_diary = Path(self.out).exists()
            return self.diary_rc, "", "refused" if self.diary_rc else ""
        if script == "wm-drain-goals.sh":
            return 0, json.dumps(self.verdict), ""
        raise AssertionError(script)

    def diary(self):
        return [json.loads(c[2]) for c in self.calls if c[0] == "execution-diary.sh"]


def _open(tmp_path, slot, zone="tight", **kw):
    f = Fake(slot, **{k: kw.pop(k) for k in list(kw) if k in ("read_rc", "diary_rc", "raw")})
    out = tmp_path / "batch.json"
    f.out = out
    code, line, payload = m.open_batch("g-9-01", zone, out, run=f, session_dir=tmp_path, **kw)
    return f, out, code, line, payload


def test_concatenated_ascending_runs_batch_the_truly_oldest_goals(tmp_path):
    # Two ascending runs: slot[:3] is the newer run's head, not the oldest.
    slot = [e("g-b", "2026-12-10T05"), e("g-c", "2026-12-10T06"), e("g-d", "2026-12-10T07"),
            e("g-a", "2026-12-01T01"), e("g-e", "2026-12-01T02"), e("g-f", "2026-12-01T03"),
            e("g-g", "2026-12-01T04")]
    f, out, code, line, p = _open(tmp_path, slot)
    assert code == 0 and p["batch_goal_ids"] == ["g-a", "g-e", "g-f"]
    doc = json.loads(out.read_text())
    assert [x["goal_id"] for x in doc["entries"]] == ["g-a", "g-e", "g-f"]
    assert p["n_slot"] == 7 and p["left"] == 4 and line.startswith("batch: 3 entr(ies) / 3 goal(s)")


def test_a_goal_takes_all_its_entries_and_goal_is_an_alias(tmp_path):
    slot = [e("g-a", "2026-12-01T01"), e("g-z", "2026-12-02T01"),
            e("g-a", "2026-12-09T01", key="goal"), e("g-y", "2026-12-03T01"), e("g-x", "2026-12-04T01")]
    f, out, code, line, p = _open(tmp_path, slot)
    assert p["batch_goal_ids"] == ["g-a", "g-z", "g-y"]
    entries = json.loads(out.read_text())["entries"]
    assert len(entries) == 4 and {"goal": "g-a", "observation": "o", "_item_ts": "2026-12-09T01"} in entries


def test_residue_is_counted_and_never_batched(tmp_path):
    slot = [e(None, "2026-01-01"), "not-a-dict", e("g-a", "2026-12-01"), e("  ", "2026-01-02")]
    f, out, code, line, p = _open(tmp_path, slot)
    assert p["residue"] == 3 and p["batch_goal_ids"] == ["g-a"] and p["n_batch_entries"] == 1


def test_missing_item_ts_ranks_oldest(tmp_path):
    slot = [e("g-a", "2026-12-01"), e("g-b", None), e("g-c", "2026-12-02"), e("g-d", "2026-12-03")]
    f, out, code, line, p = _open(tmp_path, slot)
    assert p["batch_goal_ids"] == ["g-b", "g-a", "g-c"]


def test_zone_sets_k():
    slot = [e(f"g-{i:02d}", f"2026-12-01T{i:02d}") for i in range(30)]
    for zone, k in (("tight", 3), ("normal", 10), ("fresh", 25)):
        ids, entries, residue, unattributed = m.choose(slot, m.K_BY_ZONE[zone])
        assert len(ids) == k == len(entries)


def test_no_budget_file_reads_tight_and_a_fresh_one_is_used(tmp_path):
    assert m.resolve_zone(None, tmp_path) == ("tight", "default")
    assert m.resolve_zone(None, None) == ("tight", "default")
    now = datetime(2026, 12, 20, 10, 0, 0)
    (tmp_path / "context-budget.json").write_text(
        json.dumps({"zone": "normal", "updated_at": "2026-12-20T09:58:00"}))
    assert m.resolve_zone(None, tmp_path, now) == ("normal", "context-budget")
    # A stale reading is not a reading of now: it never widens the batch.
    assert m.resolve_zone(None, tmp_path, datetime(2026, 12, 20, 12, 0, 0)) == ("tight", "default")
    assert m.resolve_zone("fresh", tmp_path, now) == ("fresh", "arg")


def test_existing_out_is_refused_before_any_read(tmp_path):
    out = tmp_path / "batch.json"
    out.write_text("old")
    f = Fake([e("g-a", "1")])
    code, line, p = m.open_batch("g-9-01", "tight", out, run=f, session_dir=tmp_path)
    assert code == 2 and p["error"] == "out_exists" and f.calls == [] and out.read_text() == "old"


def test_fired_record_is_written_after_the_file_and_before_open_returns(tmp_path):
    slot = [e("g-a", "2026-12-01"), e("g-b", "2026-12-02"), e("g-a", "2026-12-03")]
    f, out, code, line, p = _open(tmp_path, slot)
    assert f.file_at_diary is True and p["provenance"] == "recorded"
    [rec] = f.diary()
    assert rec == {"entry_type": "observation", "goal_id": "g-9-01",
                   "content": "worker-spark-replay: FIRED, 3 observation(s) from g-a, g-b"}
    assert dedup._replay_row_completed(rec["content"])
    assert [c[0] for c in f.calls] == ["wm-read.sh", "execution-diary.sh"]
    assert f.calls[0][1] == ("spark_capture", "--json", "--exclude-replay")


def test_empty_slot_writes_the_checked_record(tmp_path):
    for slot in (None, [], {}):
        f, out, code, line, p = _open(tmp_path, slot)
        assert code == 0 and p["state"] == "empty" and line.startswith("empty:")
        assert f.diary() == [{"entry_type": "observation", "goal_id": "g-9-01",
                              "content": "worker-spark-replay: checked, 0 observations"}]
        assert dedup._replay_row_completed(f.diary()[0]["content"]) and not out.exists()


def test_residue_only_slot_records_checked_and_writes_no_batch(tmp_path):
    f, out, code, line, p = _open(tmp_path, [e(None, "1")])
    assert code == 0 and p["state"] == "residue-only" and not out.exists()
    assert f.diary()[0]["content"] == "worker-spark-replay: checked, 0 observations"


def test_unreadable_slot_exits_2_and_writes_no_record(tmp_path):
    for kw in ({"read_rc": 3}, {"raw": "not json"}, {"raw": '"a string"'}, {"raw": '{"k": 1}'}):
        f, out, code, line, p = _open(tmp_path, None, **kw)
        assert code == 2 and p["error"] == "slot_unreadable" and f.diary() == [], kw
        assert not out.exists()


def test_refused_provenance_removes_the_batch_file(tmp_path):
    f, out, code, line, p = _open(tmp_path, [e("g-a", "1")], diary_rc=1)
    assert code == 3 and p["provenance"] == "refused" and not out.exists()
    f, out, code, line, p = _open(tmp_path, [], diary_rc=1)
    assert code == 3 and p["provenance"] == "refused"


def _batch(tmp_path, ids, n):
    b = tmp_path / "b.json"
    b.write_text(json.dumps({"closing_goal": "g-9-01", "batch_goal_ids": ids,
                             "entries": [e(ids[0], "1")] * n}))
    return b


def test_drain_posts_the_goal_ids_and_kept_is_expected(tmp_path):
    f = Fake(verdict={"ok": True, "removed": 3, "kept": 40})
    code, line, p = m.drain_batch(_batch(tmp_path, ["g-a", "g-b"], 3), run=f)
    assert code == 0 and p["removed"] == 3 and p["kept"] == 40
    assert f.calls == [("wm-drain-goals.sh", ("spark_capture",), '["g-a", "g-b"]')]


def test_drain_removing_more_than_batched_exits_3(tmp_path):
    f = Fake(verdict={"ok": True, "removed": 5, "kept": 0})
    code, line, p = m.drain_batch(_batch(tmp_path, ["g-a"], 3), run=f)
    assert code == 3 and p["drained_unread"] == 2 and "drained unread" in line


def test_drain_refuses_a_bad_file_or_a_failed_call(tmp_path):
    code, line, p = m.drain_batch(tmp_path / "missing.json", run=Fake())
    assert code == 2 and p["error"] == "batch_unreadable"
    code, line, p = m.drain_batch(_batch(tmp_path, ["g-a"], 1), run=Fake(verdict={"error": "x"}))
    assert code == 2 and p["error"] == "drain_failed"


def test_wrapper_runs_the_script():
    r = subprocess.run([BASH, str(CMD_SH), "open", "--help"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "--closing-goal" in r.stdout


def test_skill_and_digest_use_the_calls_and_keep_both_provenance_literals():
    text = SKILL.read_text(encoding="utf-8")
    sec = text[text.index("### Worker Spark Replay"):text.index("## Spark Check")]
    sec += DIGEST.read_text(encoding="utf-8")
    assert "spark-capture-batch.sh open --closing-goal" in sec
    assert "spark-capture-batch.sh drain --batch" in sec
    assert "worker-spark-replay: checked, 0 observations" in sec
    assert "worker-spark-replay: FIRED" in sec
    assert "wm-read.sh spark_capture" not in sec  # the model no longer reads the whole slot
