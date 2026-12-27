"""loop-state-bump-counters.py --evolution-fired stamps last_evolution_at_time.

LLM-reduction item 468. aspirations-evolve's Maintenance Cadence Write used to
make two calls for one event: a hand-quoted `wm-set.sh last_evolution_at_time`
and then the bump. The bump now writes the stamp in the same locked write as the
evolution counters, with the value and slot_meta wm-set produced. The op exits 0
whatever happens, so every stamp that did not land prints a NOT STAMPED line
(the skill runs its wm-set fallback on it), the missing-WM branch included.
Without --evolution-fired the script's output and writes are unchanged.

Fixture working memory only: MIND_AGENT_DIR points the script at tmp_path and
also skips the evolution-log append (the _paths.py test seam).
"""

from __future__ import annotations

import copy
import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

SCRIPTS = Path(__file__).resolve().parents[1]
HELPER = SCRIPTS / "loop-state-bump-counters.py"
SKILL = SCRIPTS.parents[1] / ".claude" / "skills" / "aspirations-evolve" / "SKILL.md"
ISO = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")


def _env(agent_dir):
    env = {k: v for k, v in os.environ.items()
           if k not in ("BODY_WM_PATH", "BODY_ROLE", "MIND_SID", "MIND_GOAL_ID")}
    env["MIND_AGENT_DIR"] = str(agent_dir)
    env["MIND_AGENT"] = "test-agent-isolated"
    return env


def _seed(tmp_path, wm=None, text=None):
    agent_dir = tmp_path / "agent"
    (agent_dir / "session").mkdir(parents=True)
    path = agent_dir / "session" / "working-memory.yaml"
    if text is not None:
        path.write_text(text, encoding="utf-8")
    elif wm is not None:
        path.write_text(yaml.safe_dump(wm, sort_keys=False), encoding="utf-8")
    return agent_dir, path


def _run(agent_dir, *args, env=None):
    return subprocess.run([sys.executable, str(HELPER), *args],
                          env=env or _env(agent_dir), capture_output=True, text=True,
                          timeout=60)


def _own_lines(stderr):
    """stderr minus _paths.py's fixture-agent WARN, which every run here prints."""
    return [l for l in stderr.splitlines() if not l.startswith("[_paths]")]


def _base_wm():
    return {"slots": {"loop_state": {"goals_completed": 7, "evolutions": 2}}}


def _import_helper():
    spec = importlib.util.spec_from_file_location("loop_state_bump_counters_stamp", HELPER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_stamps_the_slot_as_wm_set_did(tmp_path):
    agent_dir, path = _seed(tmp_path, _base_wm())
    r = _run(agent_dir, "--evolution-fired")
    assert r.returncode == 0, r.stderr
    wm = yaml.safe_load(path.read_text(encoding="utf-8"))
    stamp = wm["slots"]["last_evolution_at_time"]
    # the bare ISO string wm-set.sh stored from `echo '"<date>"'`
    assert isinstance(stamp, str) and ISO.fullmatch(stamp), stamp
    assert wm["slots"]["loop_state"]["evolutions"] == 3
    meta = wm["slot_meta"]["last_evolution_at_time"]
    assert meta["update_count"] == 1 and ISO.fullmatch(meta["updated_at"])
    assert f"last_evolution_at_time stamped {stamp}" in r.stderr
    assert "NOT STAMPED" not in r.stderr


def test_slot_meta_advances_like_wm_set(tmp_path):
    wm = _base_wm()
    wm["slots"]["last_evolution_at_time"] = "2026-01-01T00:00:00"
    wm["slot_meta"] = {"last_evolution_at_time": {
        "updated_at": "2026-01-01T00:00:00", "accessed_at": None, "update_count": 4}}
    agent_dir, path = _seed(tmp_path, wm)
    r = _run(agent_dir, "--evolution-fired")
    assert r.returncode == 0, r.stderr
    after = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert after["slots"]["last_evolution_at_time"] != "2026-01-01T00:00:00"
    assert after["slot_meta"]["last_evolution_at_time"]["update_count"] == 5
    assert after["slot_meta"]["last_evolution_at_time"]["updated_at"] != "2026-01-01T00:00:00"


def test_one_locked_write_carries_counter_and_stamp(tmp_path, monkeypatch):
    _, path = _seed(tmp_path, _base_wm())
    h = _import_helper()
    writes = []
    import wm as wm_mod  # the op imports it when it writes
    real = wm_mod.write_yaml

    def _record(p, data):
        writes.append(copy.deepcopy(data))
        return real(p, data)

    monkeypatch.setattr(wm_mod, "write_yaml", _record)
    report = {}
    assert h._run_field_op(path, "evolution-fired", {"stamp": "2026-03-04T05:06:07"}, report) == 0
    assert len(writes) == 1
    assert writes[0]["slots"]["loop_state"]["evolutions"] == 3
    assert writes[0]["slots"]["last_evolution_at_time"] == "2026-03-04T05:06:07"
    assert report["wm"]["slots"]["last_evolution_at_time"] == "2026-03-04T05:06:07"
    assert "error" not in report


def test_missing_wm_prints_not_stamped(tmp_path):
    agent_dir = tmp_path / "agent"
    agent_dir.mkdir()
    r = _run(agent_dir, "--evolution-fired")
    assert r.returncode == 0
    assert "last_evolution_at_time NOT STAMPED (working memory file missing" in r.stderr
    assert "stamped " not in r.stderr.replace("NOT STAMPED", "")
    assert not (agent_dir / "session" / "working-memory.yaml").exists()


def test_non_mapping_wm_prints_not_stamped(tmp_path):
    agent_dir, path = _seed(tmp_path, text="- a\n- b\n")
    r = _run(agent_dir, "--evolution-fired")
    assert r.returncode == 0
    assert "NOT STAMPED (nothing written" in r.stderr
    assert path.read_text(encoding="utf-8") == "- a\n- b\n"


def test_lock_failure_prints_not_stamped(tmp_path, monkeypatch, capsys):
    _, path = _seed(tmp_path, _base_wm())
    h = _import_helper()

    def _boom(*a, **kw):
        raise TimeoutError("held")

    monkeypatch.setattr(h, "acquire_lock", _boom)
    report = {}
    assert h._run_field_op(path, "evolution-fired", {"stamp": "2026-03-04T05:06:07"}, report) == 0
    h._report_evolution_stamp("2026-03-04T05:06:07", report)
    err = capsys.readouterr().err
    assert "NOT STAMPED (lock acquire failed: held)" in err
    assert "last_evolution_at_time" not in yaml.safe_load(path.read_text(encoding="utf-8"))["slots"]


def test_write_failure_prints_not_stamped(tmp_path, monkeypatch, capsys):
    _, path = _seed(tmp_path, _base_wm())
    before = path.read_text(encoding="utf-8")
    h = _import_helper()

    def _boom(*a, **kw):
        raise OSError("disk full")

    import wm as wm_mod
    monkeypatch.setattr(wm_mod, "write_yaml", _boom)
    report = {}
    h._run_field_op(path, "evolution-fired", {"stamp": "2026-03-04T05:06:07"}, report)
    h._report_evolution_stamp("2026-03-04T05:06:07", report)
    err = capsys.readouterr().err
    assert "NOT STAMPED (write failed: disk full)" in err
    assert "stamped 2026" not in err
    assert path.read_text(encoding="utf-8") == before


def test_report_never_claims_a_stamp_the_read_back_lacks(capsys):
    h = _import_helper()
    h._report_evolution_stamp("2026-03-04T05:06:07",
                              {"wm": {"slots": {"last_evolution_at_time": "2026-01-01T00:00:00"}}})
    h._report_evolution_stamp("2026-03-04T05:06:07", {"wm": {}})
    h._report_evolution_stamp("2026-03-04T05:06:07",
                              {"wm": {"slots": {"last_evolution_at_time": "2026-03-04T05:06:07"}}})
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 3
    assert "NOT STAMPED (read-back shows '2026-01-01T00:00:00'" in lines[0]
    assert "NOT STAMPED (read-back shows None" in lines[1]
    assert lines[2].endswith("last_evolution_at_time stamped 2026-03-04T05:06:07")


def test_import_failure_prints_not_stamped_only_for_evolution(tmp_path):
    fake = tmp_path / "fakeyaml"
    fake.mkdir()
    (fake / "yaml.py").write_text("raise ImportError('no yaml here')\n", encoding="utf-8")
    agent_dir, path = _seed(tmp_path, _base_wm())
    env = _env(agent_dir)
    env["PYTHONPATH"] = str(fake)
    r = _run(agent_dir, "--evolution-fired", env=env)
    assert r.returncode == 0
    assert "NOT STAMPED (import failed: no yaml here)" in r.stderr
    r2 = _run(agent_dir, "--reset-alignment", env=env)
    assert r2.returncode == 0 and r2.stderr == ""


def test_other_modes_do_not_stamp(tmp_path):
    agent_dir, path = _seed(tmp_path, _base_wm())
    for args in (["--reset-alignment"], ["--outcome", "deep"], ["--all-blocked-marker"]):
        r = _run(agent_dir, *args)
        assert r.returncode == 0, r.stderr
        assert "STAMPED" not in r.stderr and "stamped" not in r.stderr
    wm = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert "last_evolution_at_time" not in wm["slots"]
    assert "last_evolution_at_time" not in wm.get("slot_meta", {})
    empty = tmp_path / "empty"
    empty.mkdir()
    r = _run(empty, "--reset-alignment")
    assert r.returncode == 0 and _own_lines(r.stderr) == []


def test_skill_calls_the_bump_once_and_keeps_wm_set_as_the_fallback():
    text = SKILL.read_text(encoding="utf-8")
    section = text.split("### Maintenance Cadence Write", 1)[1].split("### Return Protocol", 1)[0]
    lines = [l for l in section.splitlines() if l.strip()]
    calls = [i for i, l in enumerate(lines)
             if l.startswith("py -3 core/scripts/loop-state-bump-counters.py --evolution-fired")]
    fallback = [i for i, l in enumerate(lines)
                if "bash core/scripts/wm-set.sh last_evolution_at_time" in l]
    assert len(calls) == 1 and len(fallback) == 1
    assert calls[0] < fallback[0]
    assert "NOT STAMPED" in lines[fallback[0] - 1]
    # A bump that never ran (no py launcher, a crash before the report) prints neither line.
    assert "no `stamped` line" in lines[fallback[0] - 1]
    assert "RESOLVED 2026-04-20" not in section
