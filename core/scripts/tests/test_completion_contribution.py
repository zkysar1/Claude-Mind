"""Tests for completion-contribution.py (agent-completion-report Contribution section)."""
import importlib.util
import json
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("cc", HERE.parent / "completion-contribution.py")
cc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cc)

BASE = {"goals_completed_count": 10, "routine_ratio": 0.4, "confirmed": 2, "corrected": 1,
        "debt_closure_events": 0, "debt_closure_node_keys": [], "outcome_delta_available": False,
        "any_substantive_move": False, "divergence": False, "substantive_data": {}}


def text(**kw):
    v = dict(BASE)
    v.update(kw)
    return cc.render(v)[0]


def test_goals_line_with_routine_clause_and_without():
    assert "Goals delivered: 10 this window, of which ~4 were upkeep" in text()
    assert "Goals delivered: 10 this window." in text(routine_ratio="N/A")


def test_upkeep_rows_order_limit_and_two_sentences():
    data = {"g-%d" % i: {"hits": i % 2, "runs": 10 + i, "last": "2026-12-0%dT01:00:00" % (i % 9 + 1)}
            for i in range(7)}
    data["g-zero"] = {"hits": 0, "runs": 0, "last": None}
    t = text(substantive_data=data)
    rows = [l for l in t.splitlines() if l.startswith("      - ")]
    assert [r.split(":")[0].strip("- ") for r in rows] == ["g-6", "g-5", "g-4", "g-3", "g-2"]
    assert "g-zero" not in t and "0 runs" not in t
    assert "lifetime 1 catch(es) / 15 runs, last catch 2026-12-06 -- a non-zero lifetime" in t
    assert "lifetime 0 catch(es) / 16 runs, last catch 2026-12-07 -- a clean lifetime across 16 runs" in t


def test_learning_debt_and_outcome_lines():
    t = text(debt_closure_events=3, debt_closure_node_keys=["a", "b"],
             outcome_delta_available=True, any_substantive_move=True, outcome_summary="signups +12")
    assert "Learning banked: 2 hypotheses confirmed + 1 corrected." in t
    assert "Debt retired: 3 knowledge-debt item(s) closed across\n   2 node(s)" in t
    assert "Outcomes moved: signups +12" in t


def test_flat_only_on_divergence_and_never_on_unmeasurable():
    assert "Outcomes flat this window" in text(outcome_delta_available=True, divergence=True)
    t = text(outcome_delta_available=True, divergence="UNMEASURABLE")
    assert "Outcomes flat" not in t and "Outcomes moved" not in t


def test_section_omitted_when_nothing_qualifies():
    assert text(goals_completed_count=0, confirmed=0, corrected=0) == ""


def test_header_and_closing_line():
    t = text()
    assert t.startswith(cc.HEADER + "\n") and t.endswith("These wins are real. Carry them into the next session.")


def test_cli_prints_nothing_when_omitted_and_json_shape(capsys):
    assert cc.main([], stdin=json.dumps(dict(BASE, goals_completed_count=0, confirmed=0, corrected=0))) == 0
    assert capsys.readouterr().out == ""
    assert cc.main(["--json"], stdin=json.dumps(BASE)) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["omitted"] is False and out["upkeep_rows"] == []
    assert cc.main([], stdin="nope") == 2


# ---- --gather: the values read from completion-report.sh gather's index.json ----

crspec = importlib.util.spec_from_file_location("cr_for_cc", HERE.parent / "completion-report.py")
cr = importlib.util.module_from_spec(crspec)
crspec.loader.exec_module(cr)

SINCE = "2026-12-18T09:00:00"
HITS = {"g-1": {"hits": 2, "runs": 30, "last": "2026-12-17T01:00:00", "rate": 0.067},
        "g-3": {"hits": 0, "runs": 12, "last": None, "rate": 0.0}}
HITS.update({"g-pad-%03d" % i: {"hits": 0, "runs": 0, "last": None, "rate": None, "unreadable": True}
             for i in range(60)})  # over INLINE_MAX, so step 13 lands in an out_file


class Phase2:
    """Answers each gather read like its script; `fail` maps script to (rc, out, err)."""

    def __init__(self, fail=None, delta=None):
        self.fail = fail or {}
        self.delta = delta or {"sources": {}, "any_substantive_move": False, "divergence": True}

    def __call__(self, script, args, timeout, env):
        if script in self.fail:
            return self.fail[script]
        if script == "recent-completions-packet.sh" and args[0] == "--journal":
            return 0, json.dumps({"goals_completed": ["g-1", "g-2", "g-3"], "by_aspiration": [
                {"asp_id": "asp-1", "goals": [{"id": "g-1", "recurring": True}, {"id": "g-3", "recurring": True}]}],
                "debt_closures": {"events": 2, "node_keys": ["n-a", "n-b", "n-c"], "sample": []}}), ""
        if script == "pipeline-read.sh" and args[0] == "--resolved-since":
            return 0, json.dumps({"counts": {"by_outcome": {"CONFIRMED": 4, "CORRECTED": 1, "PARTIAL": 2}}}), ""
        if script == "system-health-metrics.sh":
            return 0, json.dumps({"routine_ratio": 0.5, "errors": []}), ""
        if script == "outcome_source_delta.py":
            return 0, json.dumps(self.delta), ""
        if script == "recurring-hit-rates.sh":
            return 0, json.dumps(HITS), ""
        if script in ("grant-use.sh", "aspirations-read.sh"):
            return 0, "plain text\n", ""
        return 0, json.dumps({"count": 1}), ""


def staged(tmp_path, since=SINCE, outcome=True, **kw):
    world, session = tmp_path / "world", tmp_path / "session"
    world.mkdir(exist_ok=True)
    session.mkdir(exist_ok=True)
    if outcome:
        (world / "outcome-metrics.yaml").write_text("version: 1\n")
    return cr.gather("a", since, out_dir=tmp_path / "scratch", run=Phase2(**kw), session=session, world_dir=world)


def run(tmp_path, capsys, index, *args, fill=None):
    rc = cc.main(["--gather", index["dir"], *args], stdin=fill, root=tmp_path)
    got = capsys.readouterr()
    return rc, got.out, got.err


SAME = {"goals_completed_count": 3, "routine_ratio": 0.5, "confirmed": 4, "corrected": 1,
        "debt_closure_events": 2, "debt_closure_node_keys": ["n-a", "n-b", "n-c"],
        "outcome_delta_available": True, "any_substantive_move": False, "divergence": True,
        "substantive_data": HITS}


def test_gather_gives_the_same_text_as_the_hand_built_json(tmp_path, capsys):
    index = staged(tmp_path)
    assert "out_file" in index["steps"]["13_recurring_hits"] and "out" in index["steps"]["1_completions"]
    rc, out, err = run(tmp_path, capsys, index)
    assert rc == 0 and err == ""
    assert cc.main([], stdin=json.dumps(SAME)) == 0
    assert out == capsys.readouterr().out
    assert "Goals delivered: 3 this window, of which ~2 were upkeep" in out
    assert "Learning banked: 4 hypotheses confirmed + 1 corrected." in out
    assert "Debt retired: 2 knowledge-debt item(s) closed across\n   3 node(s)" in out
    assert "g-1: lifetime 2 catch(es) / 30 runs, last catch 2026-12-17" in out and "Outcomes flat" in out


def test_a_failed_step_is_named_never_a_zero_and_fill_supplies_it(tmp_path, capsys):
    index = staged(tmp_path, fail={"pipeline-read.sh": (1, "", "daemon down")})
    rc, out, err = run(tmp_path, capsys, index)
    assert rc == 3 and out == ""
    assert "confirmed not read: step 4_hypotheses is failed (rc 1)" in err
    assert "corrected not read: step 4_hypotheses is failed (rc 1)" in err and "--fill" in err
    rc, out, err = run(tmp_path, capsys, index, "--fill", fill='{"confirmed": 4, "corrected": 1}')
    assert rc == 0 and "Learning banked: 4 hypotheses confirmed + 1 corrected." in out


def test_fill_never_replaces_a_value_the_gather_read(tmp_path, capsys):
    index = staged(tmp_path)
    rc, out, err = run(tmp_path, capsys, index, "--fill", fill='{"goals_completed_count": 99}')
    assert rc == 0 and "Goals delivered: 3 this window" in out
    assert "goals_completed_count was read from the gather" in err


def test_lifetime_names_the_skipped_steps_values(tmp_path, capsys):
    index = staged(tmp_path, since="lifetime")
    rc, out, err = run(tmp_path, capsys, index)
    assert rc == 3 and out == ""
    for k in ("goals_completed_count", "debt_closure_events", "confirmed", "substantive_data"):
        assert "%s not read: step " % k in err and "is skipped (lifetime" in err, k
    assert "routine_ratio not read" not in err and "outcome_delta_available not read" not in err


def test_the_outcome_sentence_stays_the_models(tmp_path, capsys):
    index = staged(tmp_path, delta={"sources": {"git": {"delta_summary": "+3 merges"}},
                                    "any_substantive_move": True, "divergence": False})
    rc, out, err = run(tmp_path, capsys, index)
    assert rc == 3 and out == "" and "outcome_summary not read: it is your sentence" in err
    rc, out, err = run(tmp_path, capsys, index, "--outcome-summary", "three PRs merged")
    assert rc == 0 and "Outcomes moved: three PRs merged — the" in out


def test_no_outcome_file_needs_no_delta_values(tmp_path, capsys):
    index = staged(tmp_path, outcome=False)
    rc, out, err = run(tmp_path, capsys, index)
    assert rc == 0 and err == "" and "Outcomes" not in out


def test_an_unreadable_out_file_is_named(tmp_path, capsys):
    index = staged(tmp_path)
    Path(index["steps"]["13_recurring_hits"]["out_file"]).unlink()
    rc, out, err = run(tmp_path, capsys, index)
    assert rc == 3 and "substantive_data not read: step 13_recurring_hits's out_file is unreadable" in err


def test_missing_index_or_bad_fill_exits_2(tmp_path, capsys):
    assert cc.main(["--gather", str(tmp_path / "nowhere")], root=tmp_path) == 2
    index = staged(tmp_path)
    assert cc.main(["--gather", index["dir"], "--fill"], stdin="[1]", root=tmp_path) == 2
    try:
        cc.main(["--fill"], stdin="{}")
    except SystemExit as e:
        assert e.code == 2
    else:
        raise AssertionError("--fill without --gather was accepted")


def test_the_cli_resolves_the_index_without_an_injected_root(tmp_path):
    import os
    import subprocess
    import sys
    index = staged(tmp_path)
    # The stdout encoding a Windows pipe gets with neither PYTHONUTF8 nor the wrapper's PYTHONIOENCODING: the
    # section's arrow must still print, on every platform.
    env = {k: v for k, v in os.environ.items() if k != "PYTHONUTF8"}
    env["PYTHONIOENCODING"] = "cp1252"
    p = subprocess.run([sys.executable, str(HERE.parent / "completion-contribution.py"), "--gather", index["dir"]],
                       capture_output=True, encoding="utf-8", timeout=60, env=env)
    assert p.returncode == 0 and p.stdout.startswith(cc.HEADER) and p.stderr == ""
    assert "\u2192 Upkeep is the connective tissue" in p.stdout


@pytest.mark.parametrize("mode", ["values", "fill"])
def test_non_ascii_text_on_stdin_comes_back_intact(tmp_path, mode):
    import os
    import subprocess
    import sys
    summary = "three PRs merged \u2014 caf\u00e9"
    if mode == "values":
        args, given = [], dict(BASE, outcome_delta_available=True, any_substantive_move=True, outcome_summary=summary)
    else:
        index = staged(tmp_path, delta={"sources": {"git": {"delta_summary": "+3 merges"}},
                                        "any_substantive_move": True, "divergence": False})
        args, given = ["--gather", index["dir"], "--fill"], {"outcome_summary": summary}
    # Neither PYTHONUTF8 nor the wrapper's PYTHONIOENCODING, UTF-8 mode off and no locale coercion: stdin decodes
    # as the platform's default (cp1252 on a Windows pipe, ASCII under the C locale) unless the script sets it.
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
    env.update(LC_ALL="C", PYTHONCOERCECLOCALE="0")
    p = subprocess.run([sys.executable, "-X", "utf8=0", str(HERE.parent / "completion-contribution.py"), *args],
                       input=json.dumps(given, ensure_ascii=False).encode("utf-8"), capture_output=True,
                       timeout=60, env=env)
    assert p.returncode == 0 and p.stderr == b""
    assert ("Outcomes moved: " + summary).encode("utf-8") in p.stdout


def test_a_byte_that_is_not_utf8_on_stdin_prints_a_replacement_sign(tmp_path):
    # bravo's note on PR 841: stdin is read with errors="replace", so one bad byte costs one sign, not the
    # section; with "strict" the read raises and the run exits 1, as it did before that PR.
    import os
    import subprocess
    import sys
    given = json.dumps(dict(BASE, outcome_delta_available=True, any_substantive_move=True,
                            outcome_summary="caf@ merged")).encode("ascii").replace(b"caf@", b"caf\xe9")
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
    env.update(LC_ALL="C", PYTHONCOERCECLOCALE="0")
    p = subprocess.run([sys.executable, "-X", "utf8=0", str(HERE.parent / "completion-contribution.py")],
                       input=given, capture_output=True, timeout=60, env=env)
    assert p.returncode == 0 and p.stderr == b""
    out = p.stdout.decode("utf-8")
    assert out.startswith(cc.HEADER) and "Outcomes moved: caf\ufffd merged" in out


def test_the_skill_calls_gather_mode():
    skill = (HERE.parents[2] / ".claude/skills/agent-completion-report/SKILL.md").read_text(encoding="utf-8")
    para = skill[skill.index("{Contribution section"):skill.index("Full report saved to")]
    assert "completion-contribution.sh --gather" in para and "--outcome-summary" in para and "--fill" in para
    assert '--gather "<step 0\'s dir>"' in para  # quoted: a Windows dir prints with backslashes


def test_a_failed_step_11_alone_names_only_the_routine_ratio(tmp_path, capsys):
    index = staged(tmp_path, fail={"system-health-metrics.sh": (1, "", "boom")})
    rc, out, err = run(tmp_path, capsys, index)
    assert rc == 3 and out == "" and "routine_ratio not read" in err
    assert [ln for ln in err.splitlines() if " not read: " in ln] == [ln for ln in err.splitlines()
                                                                       if ln.startswith("contribution: routine_ratio")]
    rc, out, err = run(tmp_path, capsys, index, "--fill", fill='{"routine_ratio": 0.5}')
    assert rc == 0 and "of which ~2 were upkeep" in out


def test_a_null_divergence_is_not_read_as_not_flat(tmp_path, capsys):
    index = staged(tmp_path, delta={"sources": {}, "any_substantive_move": False, "divergence": None})
    rc, out, err = run(tmp_path, capsys, index)
    assert rc == 3 and out == "" and "divergence not read: step 12_outcome_delta gives divergence = null" in err
    rc, out, err = run(tmp_path, capsys, index, "--fill", fill='{"divergence": true}')
    assert rc == 0 and "Outcomes flat" in out


def test_an_unmeasurable_divergence_counts_as_read(tmp_path, capsys):
    index = staged(tmp_path, delta={"sources": {}, "any_substantive_move": False, "divergence": "UNMEASURABLE"})
    rc, out, err = run(tmp_path, capsys, index)
    assert rc == 0 and err == "" and out.startswith(cc.HEADER)
    assert "Outcomes flat" not in out and "Outcomes moved" not in out
