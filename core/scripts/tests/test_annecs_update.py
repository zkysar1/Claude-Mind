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


# --stamp-last-evolution (LLM-reduction item 544): Step 6's last_evolution date stamp rides this call.

def test_stamp_comes_first_and_lands_on_a_zero_cycle(monkeypatch, tmp_path, capsys):
    today = au.dt.date.today().isoformat()
    rc, calls = _main(monkeypatch, tmp_path, ["--created", "2", "--solved", "1", "--source", "agent",
                                              "--stamp-last-evolution"], {"annecs_created": 3, "annecs_solved": 1})
    assert rc == 0
    assert calls[0] == ("aspirations-meta-update.sh", ("--source", "agent", "last_evolution", today), None)
    assert [c[0] for c in calls[1:]] == ["aspirations-read.sh", "aspirations-meta-update.sh",
                                         "aspirations-meta-update.sh", "evolution-log-append.sh"]
    assert json.loads(capsys.readouterr().out)["written"] == [
        "last_evolution", "annecs_created", "annecs_solved", "evolution-log"]
    rc, calls = _main(monkeypatch, tmp_path, ["--created", "0", "--solved", "0", "--stamp-last-evolution"], {})
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and [c[0] for c in calls] == ["aspirations-meta-update.sh", "aspirations-read.sh"]
    assert calls[0][1] == ("--source", "world", "last_evolution", today)
    assert out["written"] == ["last_evolution"] and "no ANNECS write" in out["note"]
    rc, calls = _main(monkeypatch, tmp_path, ["--created", "1", "--solved", "0", "--stamp-last-evolution",
                                              "--dry-run"], {})
    assert rc == 0 and [c[0] for c in calls] == ["aspirations-read.sh"]   # a dry run writes nothing


def test_a_failed_stamp_exits_2_and_names_what_did_land(monkeypatch, tmp_path, capsys):
    rc, calls = _main(monkeypatch, tmp_path, ["--created", "1", "--solved", "1", "--stamp-last-evolution"],
                      {}, fail="last_evolution")
    out = json.loads(capsys.readouterr().out)
    assert rc == 2 and out["error"].startswith("meta-update last_evolution exit 1: boom")
    assert out["written"] == ["annecs_created", "annecs_solved", "evolution-log"]   # still attempted
    rc, calls = _main(monkeypatch, tmp_path, ["--created", "1", "--solved", "0", "--stamp-last-evolution"],
                      {}, fail="last_evolution")
    out = json.loads(capsys.readouterr().out)
    assert rc == 2 and out["written"] == ["annecs_created", "evolution-log"]
    rc, _ = _main(monkeypatch, tmp_path, ["--created", "0", "--solved", "0", "--stamp-last-evolution"],
                  {}, fail="last_evolution")
    out = json.loads(capsys.readouterr().out)
    assert rc == 2 and out["written"] == [] and "last_evolution" in out["error"]


def test_an_unreadable_meta_still_gets_the_stamp_and_says_so(monkeypatch, tmp_path, capsys):
    calls = []

    def fake_run(script, *args, stdin=None):
        calls.append(script)
        if script == "aspirations-read.sh":
            return SimpleNamespace(returncode=3, stdout="", stderr="meta unreadable")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(au, "_run", fake_run)
    for argv, written in ((["--stamp-last-evolution"], ["last_evolution"]), ([], None)):
        calls.clear()
        monkeypatch.setattr(sys, "argv", ["annecs-update.py", "--created", "1", "--solved", "0", *argv])
        assert au.main() == 2
        out = json.loads(capsys.readouterr().out)
        assert out["error"] == "aspirations-read --meta exit 3: meta unreadable"
        assert out.get("written") == written   # without the flag the error JSON is today's
        assert calls == (["aspirations-meta-update.sh"] if argv else []) + ["aspirations-read.sh"]


def test_evolve_step6_stamps_through_the_annecs_call():
    skill = (REPO / ".claude" / "skills" / "aspirations-evolve" / "SKILL.md").read_text(encoding="utf-8")
    step6 = skill[skill.index("6. Log all changes via"):skill.index("7. Update")]
    assert "annecs-update.sh --created {created} --solved {solved} --source {asp.source} --stamp-last-evolution" in step6
    assert "aspirations-meta-update.sh --source {asp.source} last_evolution" not in step6
