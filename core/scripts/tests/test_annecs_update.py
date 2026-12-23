"""annecs-update: /aspirations-evolve Step 6's ANNECS bookkeeping, by script.

Pins read-then-set (totals = meta + this cycle, never a bare increment), the
ratio, the three trend outcomes and the stagnation flag, the history read from
the evolution log (last two annecs_update ratios, other events ignored), the
0-and-0 no-write rule, the order and content of the writes, a failed write's
exit, and that evolve calls the script. No daemon: the IO helper is replaced.
"""

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("au", SCRIPTS / "annecs-update.py")
au = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(au)


def test_read_then_set_and_ratio():
    out = au.plan({"annecs_created": 10, "annecs_solved": 4}, 2, 1, [])
    assert out["annecs_created"] == 12 and out["annecs_solved"] == 5
    assert out["previous"] == {"created": 10, "solved": 4}
    assert out["ratio"] == round(5 / 12, 3)
    assert out["trend"] == "stable" and out["history"] == 0


def test_trend_outcomes():
    assert au.plan({"annecs_created": 9, "annecs_solved": 0}, 1, 5, [0.2, 0.3])["trend"] == "improving"
    down = au.plan({"annecs_created": 9, "annecs_solved": 0}, 1, 1, [0.5, 0.3])
    assert down["trend"] == "declining" and down["stagnation"] is True
    assert au.plan({"annecs_created": 9, "annecs_solved": 0}, 1, 3, [0.2, 0.5])["trend"] == "stable"
    assert au.plan({}, 0, 2, [0.5, 0.4])["ratio"] is None


def test_prior_ratios_reads_only_annecs_entries(tmp_path):
    log = tmp_path / "evolution-log.jsonl"
    rows = [{"event": "annecs_update", "details": "created=5 solved=1 ratio=0.2 trend=stable"},
            {"event": "aspiration_created", "details": "ratio=0.99"},
            {"event": "annecs_update", "details": "created=6 solved=2 ratio=0.333 trend=improving"},
            "not json",
            {"event": "annecs_update", "details": "created=7 solved=2 ratio=0.286 trend=declining"}]
    log.write_text("\n".join(r if isinstance(r, str) else json.dumps(r) for r in rows), encoding="utf-8")
    assert au.prior_ratios(log) == [0.333, 0.286]
    assert au.prior_ratios(tmp_path / "missing.jsonl") == []


def _main(monkeypatch, tmp_path, argv, meta, fail=None):
    calls = []

    def fake_run(script, *args, stdin=None):
        calls.append((script, args, stdin))
        if script == "aspirations-read.sh":
            return SimpleNamespace(returncode=0, stdout=json.dumps(meta), stderr="")
        rc = 1 if fail and fail in (script,) + args else 0
        return SimpleNamespace(returncode=rc, stdout="", stderr="boom" if rc else "")

    monkeypatch.setattr(au, "_run", fake_run)
    monkeypatch.setenv("MIND_META", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["annecs-update.py", *argv])
    return au.main(), calls


def test_writes_in_order_with_the_new_totals(monkeypatch, tmp_path, capsys):
    rc, calls = _main(monkeypatch, tmp_path, ["--created", "2", "--solved", "1"], {"annecs_created": 3, "annecs_solved": 1})
    assert rc == 0
    names = [(c[0], c[1][-2:] if c[0] == "aspirations-meta-update.sh" else None) for c in calls]
    assert names == [("aspirations-read.sh", None), ("aspirations-meta-update.sh", ("annecs_created", "5")),
                     ("aspirations-meta-update.sh", ("annecs_solved", "2")), ("evolution-log-append.sh", None)]
    entry = json.loads(calls[-1][2])
    assert entry["event"] == "annecs_update" and entry["details"].startswith("created=5 solved=2 ratio=0.4")
    assert json.loads(capsys.readouterr().out)["written"] == ["annecs_created", "annecs_solved", "evolution-log"]


def test_zero_cycle_writes_nothing_and_failure_exits_2(monkeypatch, tmp_path, capsys):
    rc, calls = _main(monkeypatch, tmp_path, ["--created", "0", "--solved", "0"], {"annecs_created": 3})
    assert rc == 0 and [c[0] for c in calls] == ["aspirations-read.sh"]
    capsys.readouterr()
    rc, calls = _main(monkeypatch, tmp_path, ["--created", "1", "--solved", "0"], {}, fail="annecs_created")
    assert rc == 2 and "meta-update annecs_created" in json.loads(capsys.readouterr().out)["error"]
    assert [c[0] for c in calls][-1] == "aspirations-meta-update.sh"


def test_evolve_calls_the_script():
    skill = (REPO / ".claude" / "skills" / "aspirations-evolve" / "SKILL.md").read_text(encoding="utf-8")
    block = skill.split("**ANNECS metric update**", 1)[1].split("7. Update", 1)[0]
    assert "annecs-update.sh --created" in block
    assert "meta-update is a set, not an increment" in block
    assert "new_created = current_created" not in block
