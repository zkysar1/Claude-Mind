"""reflection-roi-record: /reflect --full-cycle 5.7 and 5.8's bookkeeping.

Every test injects the store reader, the locked modifier and the wrapper runner,
so none touches meta/ or calls the daemon.
"""
import copy
import importlib.util
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "reflection-roi-record.py"
CMD_SH = SCRIPTS / "reflection-roi-record.sh"
FULL_CYCLE = REPO / "core" / "config" / "reflect-modes" / "full-cycle.md"

spec = importlib.util.spec_from_file_location("reflection_roi_record", CMD_PY)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

TODAY = date(2026, 12, 19)


def hist(n, start=1):
    return [{"date": f"2026-11-{i:02d}", "modes_invoked": 2, "artifacts_produced": 1, "roi": 0.5,
             "session": i} for i in range(start, start + n)]


class Store:
    def __init__(self, data, journal=(), rc=None):
        self.data, self.journal, self.calls, self.rc = data, set(journal), [], rc or {}

    def read(self, _path):
        return copy.deepcopy(self.data)

    def modify(self, _path, fn):
        self.data = fn(copy.deepcopy(self.data))

    def run(self, script, *args):
        self.calls.append((script, args))
        rc = self.rc.get(script, 0)
        if script == "journal-read.sh":
            return rc, json.dumps([{"date": args[1]}] if args[1] in self.journal else []), ""
        if script == "aspirations-read.sh":
            return 0, json.dumps({"session_count": 77}), ""
        return rc, "{}", "refused" if rc else ""

    def go(self, **kw):
        return m.record(kw.pop("modes", 3), kw.pop("artifacts", 2), today=TODAY, run=self.run,
                        path="x.yaml", read=self.read, modify=self.modify, **kw)


def test_appends_one_row_with_the_session_default_and_no_trim_under_the_cap():
    s = Store({"roi_history": hist(5)})
    r = s.go()
    assert r["result"] == "appended" and (r["len_before"], r["len_after"], r["evicted"]) == (5, 6, 0)
    assert s.data["roi_history"][-1] == {"date": "2026-12-19", "modes_invoked": 3, "artifacts_produced": 2,
                                         "roi": 0.6667, "session": 77}
    assert "journal-read.sh" not in [c[0] for c in s.calls]


def test_trims_to_keep_only_after_the_journal_shows_each_date():
    s = Store({"roi_history": hist(20)}, journal={"2026-11-01"})
    r = s.go(session=9)
    assert r["evicted"] == 1 and r["kept_unjournaled"] == [] and r["len_after"] == 20
    assert s.data["roi_history"][0]["date"] == "2026-11-02"
    s = Store({"roi_history": hist(21)}, journal={"2026-11-02"})
    r = s.go(session=9)
    # 01 has no journal entry: kept and named, 02 evicted
    assert r["kept_unjournaled"] == ["2026-11-01"] and r["evicted"] == 1
    assert [e["date"] for e in s.data["roi_history"][:2]] == ["2026-11-01", "2026-11-03"]


def test_dry_run_writes_nothing():
    s = Store({"roi_history": hist(20)}, journal={"2026-11-01"})
    r = s.go(session=1, dry_run=True)
    assert r["result"] == "dry-run" and len(s.data["roi_history"]) == 20
    assert "meta-set.sh" not in [c[0] for c in s.calls]


def test_effectiveness_by_prefix_with_all_three_keys():
    log = [{"reflection_id": "ref-2026-12-01_h", "helpful": True},
           {"reflection_id": "ref-hyp-x", "helpful": False},
           {"reflection_id": "ref-g-1-01", "helpful": True}]
    eff = m.effectiveness(log)
    assert eff == {"execution": {"total": 1, "effective": 1, "rate": 1.0},
                   "hypothesis": {"total": 2, "effective": 1, "rate": 0.5},
                   "spark": {"total": 0, "effective": 0, "rate": 0.0}}
    s = Store({"roi_history": [], "reflection_quality_log": log})
    r = s.go(session=1)
    setcall = [c for c in s.calls if c[0] == "meta-set.sh"][0]
    assert setcall[1][:2] == ("reflection-strategy.yaml", "reflection_effectiveness_by_type")
    assert json.loads(setcall[1][2]) == eff and r["effectiveness_written"]
    assert m.line(r).endswith("effectiveness: hypothesis 1/2, execution 1/1")


def test_failed_append_and_failed_effectiveness_write_are_reported():
    s = Store({"roi_history": []})

    def boom(_p, _fn):
        raise OSError("lock timeout")
    r = m.record(1, 1, session=1, today=TODAY, run=s.run, path="x", read=s.read, modify=boom)
    assert r["result"] == "append-failed" and "lock timeout" in m.line(r)
    s = Store({"roi_history": []}, rc={"meta-set.sh": 1})
    r = s.go(session=1)
    assert r["effectiveness_written"] is False and "(NOT written)" in m.line(r)


def test_cli_checks_and_help():
    assert m.main(["--modes-invoked", "-1", "--artifacts", "0"]) == 2
    proc = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "--modes-invoked" in proc.stdout


def test_full_cycle_calls_the_script_and_keeps_the_owned_note():
    text = FULL_CYCLE.read_text(encoding="utf-8")
    s57 = text[text.index("5.7. **Meta-Reflection ROI Tracking**"):text.index("5.8. **Reflection Quality")]
    assert "reflection-roi-record.sh --modes-invoked" in s57
    assert "meta-yaml.py append" not in s57 and "g-115-4231" in s57
    s58 = text[text.index("5.8. **Reflection Quality"):text.index("6. invoke /replay")]
    assert "g-115-7398" in s58 and "STRUCTURALLY 1.0" in s58
