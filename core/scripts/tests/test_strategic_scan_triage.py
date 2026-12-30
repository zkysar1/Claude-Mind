"""strategic-scan-triage: the mechanical half of strategic scan Phase S5.

triage() takes the write function, so no test writes working memory or the
evolution log; main() runs only with --dry-run.
"""
import importlib.util
import io
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "strategic-scan-triage.py"
CMD_SH = SCRIPTS / "strategic-scan-triage.sh"
SKILL = REPO / ".claude" / "skills" / "aspirations-strategic-scan" / "SKILL.md"

spec = importlib.util.spec_from_file_location("strategic_scan_triage", CMD_PY)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class Writes:
    def __init__(self, fail=None):
        self.calls, self.fail = [], fail

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script, args, json.loads(stdin)))
        return (script != self.fail), ("boom" if script == self.fail else "")


def sig(sev, t="t", **kw):
    d = {"severity": sev, "type": t, "description": "%s %s" % (sev, t)}
    d.update(kw)
    return d


def test_sorts_caps_and_splits():
    signals = [sig("LOW", "a"), sig("HIGH", "b", evidence="e", category="infra"), sig("MEDIUM", "c"),
               sig("LOW", "d", categories=["x"], nodes=["n"]), sig("HIGH", "f")]
    w = Writes()
    rc, r = m.triage(signals, cap=4, trigger="cadence", write=w, today=date(2026, 12, 19))
    assert rc == 0 and (r["high"], r["medium"], r["low"]) == (2, 1, 1)
    assert r["dropped_by_cap"] == 1
    assert r["lines"][0] == ">> Strategic scan (cadence): 4 signal(s) detected"
    assert r["lines"][1].startswith("  [HIGH]")
    goal = r["high_goals"][0]["goal"]
    # A scan's severity orders its signals; it does not make the goal needed now.
    assert goal["title"] == "Investigate: HIGH b" and goal["priority"] == "MEDIUM"
    assert goal["origin_signal"] == "investigate:strategic-scan-b" and goal["category"] == "infra"
    assert "category" not in r["high_goals"][1]["goal"]
    assert r["scan_context"] == [sig("MEDIUM", "c")]
    wm = [c for c in w.calls if c[0] == "wm-set.sh"][0]
    assert wm[1] == ("strategic_scan_signals",)
    assert wm[2] == [{"type": "a", "description": "LOW a", "categories": [], "nodes": []}]
    log = [c for c in w.calls if c[0] == "evolution-log-append.sh"][0][2]
    assert log == {"date": "2026-12-19", "event": "strategic_scan",
                   "details": "4 signals: 2 HIGH, 1 MEDIUM, 1 LOW, trigger: cadence"}


def test_no_low_signals_writes_no_wm_slot():
    w = Writes()
    rc, r = m.triage([sig("HIGH")], cap=10, trigger="t", write=w)
    assert rc == 0 and [c[0] for c in w.calls] == ["evolution-log-append.sh"]


def test_no_signals_writes_nothing_and_exits_3():
    w = Writes()
    rc, r = m.triage([], cap=10, trigger="manual", write=w)
    assert rc == 3 and w.calls == [] and "environment is healthy" in r["line"]


def test_unrecognized_severity_is_counted_not_routed():
    w = Writes()
    rc, r = m.triage([sig("CRITICAL"), "junk", sig("LOW")], cap=10, trigger="t", write=w)
    assert r["unrecognized"] == 2 and r["signals"] == 1


def test_a_failed_write_exits_1_and_keeps_the_output():
    rc, r = m.triage([sig("LOW")], cap=10, trigger="t", write=Writes(fail="wm-set.sh"))
    assert rc == 1 and r["writes"]["strategic_scan_signals"].startswith("FAILED")
    assert r["writes"]["evolution_log"] == "appended"


def test_configured_max_reads_the_config():
    assert m.configured_max() == 10


def test_main_dry_run_and_usage(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps([sig("LOW")])))
    assert m.main(["--dry-run", "--trigger", "manual"]) == 0
    assert json.loads(capsys.readouterr().out)["writes"]["evolution_log"] == "appended"
    monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))
    assert m.main(["--dry-run"]) == 2


def test_wrapper_runs_help():
    proc = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "--dry-run" in proc.stdout


def test_skill_s5_calls_the_triage_and_keeps_the_routes():
    text = SKILL.read_text(encoding="utf-8")
    s5 = text[text.index("## Phase S5"):text.index("## Chaining")]
    assert "bash core/scripts/strategic-scan-triage.sh" in s5
    for route in ("aspirations-add-goal.sh", "/create-aspiration", "wm-set.sh strategic_scan_signals"):
        assert route in s5
    assert "signals.sort(" not in s5
