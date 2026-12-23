"""Tests for depth-estimate.py --goal ... --apply (aspirations-execute Phase 3.95).

The runner is injected: a fake aspirations-query.sh / aspirations-update-goal.sh
over an in-memory row list, so no daemon, store or file is touched.
"""
import copy
import importlib.util
import json
import os
import subprocess
from pathlib import Path

from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

SCRIPTS = Path(__file__).resolve().parents[1]
SKILL = SCRIPTS.parents[1] / ".claude" / "skills" / "aspirations-execute" / "SKILL.md"

_spec = importlib.util.spec_from_file_location("depth_estimate_apply", SCRIPTS / "depth-estimate.py")
de = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(de)


def _row(source, gid="g-1-1", **goal):
    return {"id": gid, "goal_id": gid, "asp_id": "asp-1", "source": source,
            "status": "in-progress", **goal}


class Store:
    """Answers the two wrappers the way the daemon does, over `rows`."""

    def __init__(self, rows, query_out=None, query_rc=0, fail_field=None, drop_writes=False):
        self.rows, self.calls = copy.deepcopy(rows), []
        self.query_out, self.query_rc = query_out, query_rc
        self.fail_field, self.drop_writes = fail_field, drop_writes

    def __call__(self, script, *args):
        self.calls.append((script, args))
        if script == "aspirations-query.sh":
            assert args[:2] == ("--goal-field", "id") and args[3:] == ("--full",)
            out = self.query_out if self.query_out is not None else json.dumps(
                [r for r in self.rows if r.get("goal_id") == args[2]])
            return subprocess.CompletedProcess([], self.query_rc, out, "query broke\n")
        assert script == "aspirations-update-goal.sh" and args[0] == "--source"
        source, gid, field, value = args[1:]
        if field == self.fail_field:
            return subprocess.CompletedProcess([], 1, "", "REFUSED (x): not changed\n")
        if not self.drop_writes:
            for r in self.rows:
                if r.get("id") == gid and r["source"] == source and r["status"] != "superseded":
                    r[field] = int(value) if value.isdigit() else value
        return subprocess.CompletedProcess([], 0, json.dumps({"id": gid}), "")

    def writes(self):
        return [a for s, a in self.calls if s == "aspirations-update-goal.sh"]


def test_reads_the_goal_writes_both_fields_and_prints_the_line():
    st = Store([_row("agent", title="Investigate: stale cache")])
    rc, line = de.apply("g-1-1", "agent", run=st)
    assert (rc, line) == (0, "depth: deep 2100s (research, design or investigate) written")
    assert st.writes() == [("--source", "agent", "g-1-1", "estimated_depth", "deep"),
                           ("--source", "agent", "g-1-1", "estimated_seconds", "2100")]
    assert [s for s, _ in st.calls][-1] == "aspirations-query.sh"   # the read-back
    assert st.rows[0]["estimated_depth"] == "deep" and st.rows[0]["estimated_seconds"] == 2100


def test_an_id_in_both_queues_takes_the_source_row():
    rows = [_row("world", title="Investigate the world goal"),
            _row("agent", recurring=True, title="Refresh the snapshot")]
    st = Store(rows)
    rc, line = de.apply("g-1-1", "agent", run=st)
    assert rc == 0 and line.startswith("depth: routine 75s ")
    assert "estimated_depth" not in st.rows[0] and st.rows[1]["estimated_depth"] == "routine"
    assert all(a[1] == "agent" for a in st.writes())


def test_a_superseded_stub_and_an_evicted_row_are_not_the_goal():
    rows = [_row("world", status="superseded", title="Investigate old copy"),
            {"disposition": "evicted", "goal_id": "g-1-1", "source": "world"},
            _row("world", title="Add a flag")]
    rc, line = de.apply("g-1-1", "world", run=Store(rows))
    assert rc == 0 and line == "depth: standard 360s (not recurring, at most two checks) written"


def test_no_row_two_rows_or_a_bad_reply_exits_3_with_no_tier_and_no_write():
    cases = [Store([]), Store([_row("world")]), Store([_row("agent"), _row("agent")]),
             Store([], query_out="not json"), Store([], query_out='{"a": 1}'),
             Store([], query_out="", query_rc=1)]
    for st in cases:
        rc, line = de.apply("g-1-1", "agent", run=st)
        assert rc == 3 and line.startswith("depth: goal unreadable (") and line.endswith(" - no estimate")
        assert not any(t in line for t in ("routine", "standard", "deep")), line
        assert st.writes() == []
    assert "0 live agent rows" in de.apply("g-1-1", "agent", run=Store([]))[1]
    assert "query exit 1: query broke" in de.apply("g-1-1", "agent", run=cases[-1])[1]


def test_a_failed_write_exits_4_prints_the_tier_and_stops():
    st = Store([_row("agent", title="Design the ledger")], fail_field="estimated_depth")
    rc, line = de.apply("g-1-1", "agent", run=st)
    assert rc == 4
    assert line.startswith("depth: deep 2100s (research, design or investigate) NOT WRITTEN (")
    assert "estimated_depth write exit 1: REFUSED (x): not changed" in line
    assert len(st.writes()) == 1   # seconds are not written alone


def test_a_read_back_that_disagrees_exits_4():
    st = Store([_row("agent", title="Add a flag")], drop_writes=True)
    rc, line = de.apply("g-1-1", "agent", run=st)
    assert rc == 4 and line.endswith("NOT WRITTEN (read-back has None None)")


def test_a_lost_seconds_write_alone_exits_4():
    """Both fields are compared: a lost estimated_seconds would read as an estimate of nothing."""
    st = Store([_row("agent", title="Add a flag")])
    plain = st.__call__

    def lose_seconds(script, *args):
        if script == "aspirations-update-goal.sh" and args[3] == "estimated_seconds":
            return subprocess.CompletedProcess([], 0, "{}", "")
        return plain(script, *args)
    rc, line = de.apply("g-1-1", "agent", run=lose_seconds)
    assert rc == 4 and "NOT WRITTEN (read-back has " in line and line.endswith(" None)")


def test_a_runner_that_raises_is_unreadable_not_a_crash():
    def boom(*_a):
        raise OSError("no bash")
    rc, line = de.apply("g-1-1", "agent", run=boom)
    assert rc == 3 and "query failed: no bash" in line


def test_main_prints_the_line_and_returns_its_code(capsys):
    st = Store([_row("world", title="Add a flag")])
    assert de.main(["--goal", "g-1-1", "--source", "world", "--apply"], run=st) == 0
    assert capsys.readouterr().out == "depth: standard 360s (not recurring, at most two checks) written\n"


def test_bad_arguments_exit_2_before_any_call():
    st = Store([_row("world")])
    for argv in (["--goal", "g-1-1", "--source", "world"], ["--goal", "g-1-1", "--apply"],
                 ["--goal", "g-1-1", "--source", "both", "--apply"], ["--apply"]):
        assert de.main(argv, run=st) == 2
    assert st.calls == []


def test_wrapper_refuses_goal_without_apply():
    env = dict(os.environ, MIND_AGENT=os.environ.get("MIND_AGENT", "t"))
    r = subprocess.run([BASH, (SCRIPTS / "depth-estimate.sh").as_posix(), "--goal", "g-1-1",
                        "--source", "agent"], capture_output=True, text=True, env=env, timeout=30)
    assert r.returncode == 2 and "--apply" in r.stderr and r.stdout == ""


def test_phase_3_95_makes_the_one_call():
    text = SKILL.read_text(encoding="utf-8")
    phase = text[text.index("## Phase 3.95"):text.index("## Phase 3.96")]
    assert ("${ENV_PREFIX} bash core/scripts/depth-estimate.sh --goal {goal.id} "
            "--source {source} --apply") in phase
    assert "GOAL_JSON" not in phase and "aspirations-update-goal.sh" not in phase


# --- Phase 3.96 Gate 2: the deep-tier second line -------------------------------

def _cfg(tmp_path, text):
    p = tmp_path / "aspirations.yaml"
    p.write_text(text, encoding="utf-8")
    return p


OFF = ("Gate 2: off (core/config/aspirations.yaml anticipatory_reflection.enabled: false; "
       "GATE_3_96_ENABLED unset)")


def test_gate2_reads_the_flag_with_the_skills_default(tmp_path):
    cases = {
        "anticipatory_reflection:\n  enabled: false\n": OFF,
        "anticipatory_reflection:\n  enabled: true\n":
            "Gate 2: on (core/config/aspirations.yaml anticipatory_reflection.enabled: true)",
        "other: 1\n": OFF.replace("false;", "absent, reads false;"),
        "anticipatory_reflection:\n  other: 1\n": OFF.replace("false;", "absent, reads false;"),
        "anticipatory_reflection:\n": OFF.replace("false;", "absent, reads false;"),
    }
    for text, want in cases.items():
        assert de.gate2_line(_cfg(tmp_path, text), environ={}) == want, text


def test_gate2_is_unknown_for_a_value_that_is_not_the_boolean(tmp_path):
    for value in ("0", "1", '"true"', "yes-please", ""):
        line = de.gate2_line(_cfg(tmp_path, f"anticipatory_reflection:\n  enabled: {value}\n"),
                             environ={})
        assert line.startswith("Gate 2: unknown (anticipatory_reflection.enabled is "), (value, line)
    line = de.gate2_line(_cfg(tmp_path, "anticipatory_reflection: [1]\n"), environ={})
    assert line == "Gate 2: unknown (anticipatory_reflection is not a mapping)"


def test_gate2_never_says_on_or_off_from_an_unread_file(tmp_path):
    bad = [tmp_path / "missing.yaml", tmp_path,              # absent, a directory
           _cfg(tmp_path, "a: [unclosed\n")]                  # does not parse
    for path in bad:
        for env in ({}, {"GATE_3_96_ENABLED": "1"}, {"GATE_3_96_ENABLED": "0"}):
            line = de.gate2_line(path, environ=env)
            assert line.startswith("Gate 2: unknown (config unread: "), (path, line)
    for text in ("", "- a\n- b\n"):                            # empty, not a mapping
        line = de.gate2_line(_cfg(tmp_path, text), environ={})
        assert line == "Gate 2: unknown (config unread: aspirations.yaml is not a mapping)"


def test_gate2_hands_a_set_env_override_back_to_the_skill(tmp_path):
    off = _cfg(tmp_path, "anticipatory_reflection:\n  enabled: false\n")
    for raw in ("1", "true", "YES", "on", "maybe"):
        line = de.gate2_line(off, environ={"GATE_3_96_ENABLED": raw})
        assert line.startswith(f"Gate 2: unknown (GATE_3_96_ENABLED={raw} is set"), line
    for raw in ("", "0", "false", " No ", "OFF"):
        line = de.gate2_line(off, environ={"GATE_3_96_ENABLED": raw})
        assert line == OFF.replace("GATE_3_96_ENABLED unset", f"GATE_3_96_ENABLED={raw}"), line
    on = _cfg(tmp_path, "anticipatory_reflection:\n  enabled: true\n")
    assert de.gate2_line(on, environ={"GATE_3_96_ENABLED": "0"}).startswith("Gate 2: on (")


def test_gate2_reads_the_checked_in_config_the_skill_names():
    import yaml
    assert de.CONFIG_FILE == SCRIPTS.parent / "config" / "aspirations.yaml"
    flag = (yaml.safe_load(de.CONFIG_FILE.read_text(encoding="utf-8"))
            .get("anticipatory_reflection") or {}).get("enabled")
    line = de.gate2_line(environ={})
    assert line.startswith("Gate 2: on (" if flag is True else "Gate 2: off ("), line


def _main_out(capsys, monkeypatch, cfg, rows, env=None, **store):
    monkeypatch.setattr(de, "CONFIG_FILE", cfg)
    monkeypatch.delenv("GATE_3_96_ENABLED", raising=False)
    for k, v in (env or {}).items():
        monkeypatch.setenv(k, v)
    rc = de.main(["--goal", "g-1-1", "--source", "agent", "--apply"], run=Store(rows, **store))
    return rc, capsys.readouterr().out


def test_main_adds_the_gate2_line_on_a_deep_tier_only(tmp_path, capsys, monkeypatch):
    cfg = _cfg(tmp_path, "anticipatory_reflection:\n  enabled: false\n")
    rc, out = _main_out(capsys, monkeypatch, cfg, [_row("agent", title="Investigate: x")])
    assert rc == 0 and out == ("depth: deep 2100s (research, design or investigate) written\n"
                               + OFF + "\n")
    rc, out = _main_out(capsys, monkeypatch, cfg, [_row("agent", title="Design x")],
                        fail_field="estimated_seconds")          # exit 4 still has the tier
    lines = out.splitlines()
    assert rc == 4 and len(lines) == 2 and "NOT WRITTEN (" in lines[0] and lines[1] == OFF
    for rows, first in (([_row("agent", title="Add a flag")],
                         "depth: standard 360s (not recurring, at most two checks) written"),
                        ([_row("agent", recurring=True, title="Refresh")],
                         "depth: routine 75s (recurring, no history, at most two checks) written")):
        rc, out = _main_out(capsys, monkeypatch, cfg, rows)
        assert rc == 0 and out == first + "\n"
    rc, out = _main_out(capsys, monkeypatch, cfg, [])             # exit 3: no tier, no line
    assert rc == 3 and len(out.splitlines()) == 1 and "Gate 2" not in out


def test_main_keeps_its_exit_code_when_the_config_is_unread(tmp_path, capsys, monkeypatch):
    rc, out = _main_out(capsys, monkeypatch, tmp_path / "gone.yaml",
                        [_row("agent", title="Investigate: x")], env={"GATE_3_96_ENABLED": "1"})
    lines = out.splitlines()
    assert rc == 0 and lines[0].endswith(" written")
    assert lines[1].startswith("Gate 2: unknown (config unread: FileNotFoundError")


def test_the_stdin_form_is_unchanged_for_a_deep_goal(capsys, monkeypatch):
    import io
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"title": "Investigate x"})))
    assert de.main([]) == 0
    assert capsys.readouterr().out == json.dumps(de.estimate({"title": "Investigate x"})) + "\n"


def test_phase_3_96_gate_2_reads_the_line_and_keeps_the_hand_lookup():
    text = SKILL.read_text(encoding="utf-8")
    phase = text[text.index("## Phase 3.96"):text.index("## Phase 3.97")]
    gate2 = phase[phase.index("# Gate 2:"):phase.index("Read core/config/execute-branches")]
    assert '"Gate 2: on|off|unknown (<why>)"' in gate2 and "IF off: SKIP" in gate2
    assert "IF unknown or no line:" in gate2
    assert "core/config/aspirations.yaml → anticipatory_reflection.enabled" in gate2
    assert "GATE_3_96_ENABLED" in gate2 and "IF tier != \"deep\": SKIP" in phase
