"""Tests for verify-starter-checks.py (verify-learning Section ZA and Step 1.1). Injected runner."""
import importlib.util
import json
import os
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("vsc", HERE.parent / "verify-starter-checks.py")
vsc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vsc)

NOW = datetime(2026, 12, 19, 12, 0, 0)


class Runner:
    def __init__(self, active=1, completed=None, in_progress=None, fail=()):
        self.active, self.fail, self.calls = active, set(fail), []
        self.completed = completed if completed is not None else []
        self.in_progress = in_progress if in_progress is not None else []

    def __call__(self, script, *args):
        self.calls.append((script, args))
        if script in self.fail:
            return 3, "", "no_aspiration_store"
        if script == "aspirations-read.sh":
            return 0, json.dumps([{"id": f"asp-{i}"} for i in range(self.active)]), ""
        rows = self.completed if args[1] == "completed" else self.in_progress
        return 0, json.dumps(rows), ""


def test_active_aspirations_pass_and_fail():
    r = Runner(active=2)
    assert vsc.active_aspirations(r) == ("PASS", "2 active aspirations")
    assert r.calls[0] == ("aspirations-read.sh", ("--source", "world", "--active-compact"))
    assert vsc.active_aspirations(Runner(active=0))[0] == "FAIL"


def test_recent_completions_world_only_and_windowed():
    rows = [{"id": "g-1", "source": "world", "completed_at": "2026-12-18T09:00:00"},
            {"id": "g-2", "source": "agent", "completed_at": "2026-12-18T09:00:00"},
            {"id": "g-3", "source": "world", "completed_date": "2026-12-10"},
            {"id": "g-4", "source": "world", "completed_at": "2026-11-01T00:00:00"}]
    assert vsc.recent_completions(Runner(completed=rows), now=NOW) == ("PASS", "2 goals completed in last 14d")
    assert vsc.recent_completions(Runner(completed=rows[3:]), now=NOW)[0] == "WARN"


def test_stuck_claims():
    rows = [{"id": "g-1", "source": "world", "claimed_at": "2026-12-01T00:00:00"},
            {"id": "g-2", "source": "world", "claimed_at": "2026-12-18T00:00:00"},
            {"id": "g-3", "source": "world"}]
    verdict, detail = vsc.stuck_claims(Runner(in_progress=rows), now=NOW)
    assert verdict == "WARN" and "1 goals stuck" in detail and "g-1" in detail
    assert vsc.stuck_claims(Runner(in_progress=rows[1:]), now=NOW)[0] == "PASS"


def test_self_md(tmp_path, monkeypatch):
    assert vsc.self_md(agent="")[0] == "N/A"
    import _paths
    monkeypatch.setattr(_paths, "agent_dir", lambda a: tmp_path / a)
    assert vsc.self_md(agent="alpha")[0] == "FAIL"
    (tmp_path / "alpha").mkdir()
    p = tmp_path / "alpha" / "self.md"
    p.write_text("# self\n")
    assert vsc.self_md(agent="alpha")[0] == "PASS"
    old = time.time() - 120 * 86400
    os.utime(p, (old, old))
    assert vsc.self_md(agent="alpha")[0] == "WARN"


def test_overlay_rot(tmp_path):
    stub, good = tmp_path / "stub.md", tmp_path / "good.md"
    stub.write_text("# title\nprose only\n")
    good.write_text("Check: something\n")
    many = [{"id": f"g-{i}", "source": "world"} for i in range(12)]
    verdict, detail = vsc.overlay_rot(Runner(completed=many), files=[("stub", stub), ("good", good)])
    assert verdict == "WARN" and detail.startswith("stub loaded but 0 content lines")
    assert vsc.overlay_rot(Runner(completed=many[:3]), files=[("stub", stub)])[0] == "PASS"


def test_unreadable_is_never_a_zero():
    res = vsc.run_checks(["active-aspirations", "recent-completions"], run=Runner(fail={"aspirations-read.sh"}))
    assert [r["verdict"] for r in res] == ["UNREADABLE", "WARN"]
    assert vsc.exit_code(res) == 2
    assert vsc.exit_code([{"verdict": "FAIL"}, {"verdict": "WARN"}]) == 1
    assert vsc.exit_code([{"verdict": "PASS"}, {"verdict": "N/A"}]) == 0


def test_main_prints_verdict_lines(monkeypatch, capsys):
    monkeypatch.setattr(vsc, "_run", Runner(active=3))
    assert vsc.main(["active-aspirations"]) == 0
    assert capsys.readouterr().out.strip() == "PASS: 3 active aspirations"
