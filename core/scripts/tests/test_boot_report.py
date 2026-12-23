"""Tests for boot-report.py (/boot Steps 3 and 11) and journal-append.sh --block.

LLM-reduction item 344. The readiness reads run through an injected runner, so no
daemon or live store is touched. The journal tests run a sandbox copy of the real
journal-append.sh (with its index scripts stubbed to record any call) under a temp
project root, so the block lands in a temp agent dir.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
CORE_SCRIPTS = ROOT / "core" / "scripts"
SCRIPT = CORE_SCRIPTS / "boot-report.py"
WRAPPER = CORE_SCRIPTS / "boot-report.sh"
BOOT = ROOT / ".claude" / "skills" / "boot" / "SKILL.md"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402

spec = importlib.util.spec_from_file_location("boot_report", SCRIPT)
br = importlib.util.module_from_spec(spec)
spec.loader.exec_module(br)

LABELS = ("Pipeline:", "Accuracy:", "Readiness:", "Focus:", "Alerts:", "Stage:", "Curriculum:", "Self:")


def counts(discovered=0, active=0, mp=0, resolved=0, archived=0):
    return {"discovered": discovered, "active": active, "measurement-pending": mp,
            "resolved": resolved, "archived": archived}


def replies(leaves=None, cnt=None, acc=None, patterns=0, curriculum=None):
    return {
        "--leaves": (0, json.dumps([{"key": "a/b", "article_count": 1}] if leaves is None else leaves), ""),
        "--counts": (0, json.dumps(cnt if cnt is not None else counts(2, 1, 0, 3, 9)), ""),
        "--accuracy": (0, json.dumps(acc if acc is not None else {"total_resolved": 12, "accuracy_pct": 75.0}), ""),
        "--count": (0, json.dumps({"count": patterns}), ""),
        "curriculum-status.sh": (0, json.dumps(curriculum if curriculum is not None else {
            "configured": True, "current_stage": "s2", "stage_name": "Apprentice",
            "gates_passed": 2, "gates_total": 5}), ""),
    }


def fake_run(table, calls=None, journal=None):
    def run(cmd, stdin=None):
        if calls is not None:
            calls.append(list(cmd))
        if any(str(c).endswith("journal-append.sh") for c in cmd):
            if journal is None:
                raise AssertionError("journal-append.sh was called: %r" % (cmd,))
            return journal(cmd, stdin)
        key = "curriculum-status.sh" if any(str(c).endswith("curriculum-status.sh") for c in cmd) else cmd[-1]
        return table[key]
    return run


# --- readiness -----------------------------------------------------------------------------------------

def test_union_of_resolved_and_archived_passes_the_accuracy_baseline():
    r = br.readiness(fake_run(replies(cnt=counts(0, 0, 0, 3, 9), acc={"total_resolved": 12, "accuracy_pct": 50.0})))
    gate = {g["gate"]: g for g in r["gates"]}
    assert gate["Accuracy Baseline"]["passed"] and gate["Accuracy Baseline"]["count"] == 12
    assert gate["Accuracy Baseline"]["notes"] == "Need 10+ resolved (have 12)"
    # Positive control: the same pipeline read as only its live resolved stage (3) would fail.
    r3 = br.readiness(fake_run(replies(cnt=counts(0, 0, 0, 3, 9), acc={"total_resolved": 3, "accuracy_pct": 50.0})))
    assert not {g["gate"]: g for g in r3["gates"]}["Accuracy Baseline"]["passed"]


def test_gate_counts_come_from_the_named_reads():
    leaves = [{"key": "x", "article_count": 0}, {"key": "y", "article_count": 2}, {"key": "z"}]
    r = br.readiness(fake_run(replies(leaves=leaves, cnt=counts(4, 1, 2, 3, 5), patterns=7)))
    gate = {g["gate"]: g for g in r["gates"]}
    assert gate["Domain Knowledge"]["count"] == 1 and gate["Domain Knowledge"]["notes"] == "Leaves with articles: 1 of 3"
    assert gate["First Research Completed"]["count"] == 15
    assert gate["Evaluation Tested"]["count"] == 11
    assert gate["Resolution Checking"]["count"] == 12
    assert gate["Pattern Extraction"]["count"] == 7


def test_six_gates_print_mature_and_five_print_learning():
    full = br.readiness(fake_run(replies(patterns=3)))
    assert full["passed"] == 6 and full["stage"] == "MATURE"
    text = br.render_readiness(full)
    assert text.splitlines()[0] == "## Hypothesis Readiness"
    assert "| Accuracy Baseline | YES | Need 10+ resolved (have 12) |" in text
    assert text.rstrip().endswith("Overall: 6/6 gates passed — MATURE")
    five = br.readiness(fake_run(replies(patterns=0)))
    assert five["passed"] == 5 and five["stage"] == "LEARNING"


@pytest.mark.parametrize("passed,stage", [(0, "BOOTSTRAPPING"), (2, "BOOTSTRAPPING"), (3, "OPERATIONAL"),
                                          (4, "OPERATIONAL"), (5, "LEARNING"), (6, "MATURE")])
def test_stage_bands_are_disjoint(passed, stage):
    assert br.stage_for(passed) == stage


@pytest.mark.parametrize("key,reply", [
    ("--counts", (1, "", "daemon down")),
    ("--counts", (0, "not json", "")),
    ("--counts", (0, json.dumps({"discovered": 1}), "")),
    ("--accuracy", (1, "", "boom")),
    ("--leaves", (3, "", "no daemon")),
    ("--count", (0, json.dumps({}), "")),
])
def test_an_unreadable_store_exits_2_with_no_table(key, reply, capsys):
    table = replies()
    table[key] = reply
    assert br.main(["readiness"], run=fake_run(table)) == 2
    out = capsys.readouterr()
    assert out.out == "" and "boot-report readiness:" in out.err


def test_accuracy_without_meta_is_zero_only_for_an_empty_pipeline(capsys):
    empty = br.readiness(fake_run(replies(cnt=counts(), acc={})))
    assert empty["accuracy"]["total_resolved"] == 0 and empty["passed"] == 1  # Domain Knowledge only
    assert br.main(["readiness"], run=fake_run(replies(cnt=counts(1), acc={}))) == 2


def test_json_output_carries_the_gates(capsys):
    assert br.main(["readiness", "--json"], run=fake_run(replies(patterns=1))) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["passed"] == 6 and data["stage"] == "MATURE" and len(data["gates"]) == 6


# --- journal block contents ----------------------------------------------------------------------------

def test_self_line_is_the_first_sentence_of_the_body(tmp_path):
    (tmp_path / "self.md").write_text(
        "---\ncreated: 2026-01-01\nsource: user\n---\n\n# Self\n\nI exist to learn the domain well. "
        "Second sentence.\n\nMore.\n", encoding="utf-8")
    assert br.self_line(tmp_path) == "I exist to learn the domain well."
    (tmp_path / "self.md").write_text("---\na: 1\n---\n\n", encoding="utf-8")
    assert br.self_line(tmp_path).startswith("not configured")
    (tmp_path / "self.md").unlink()
    assert br.self_line(tmp_path) == "not configured (self.md absent)"


def test_stage_line_reads_the_developmental_stage_file(tmp_path):
    assert br.stage_line(tmp_path).startswith("not assessed")
    (tmp_path / "developmental-stage.yaml").write_text(
        "overall_stage: developing\ncurrent_assessment:\n  exploration_budget: 0.4321\n", encoding="utf-8")
    assert br.stage_line(tmp_path) == "developing (exploration budget 43%)"
    (tmp_path / "developmental-stage.yaml").write_text("overall_stage: [unclosed\n", encoding="utf-8")
    with pytest.raises(br.ReadError):
        br.stage_line(tmp_path)


def test_curriculum_line_unconfigured():
    run = fake_run(replies(curriculum={"configured": False, "current_stage": None}))
    assert br.curriculum_line(run) == "not configured"
    assert br.curriculum_line(fake_run(replies())) == "Apprentice (2/5 gates)"


# --- journal-append.sh --block (sandbox copy of the real script) ---------------------------------------

COPIED = ["journal-append.sh", "_paths.sh", "_platform.sh", "_value_framing.py", "_stdin_body.sh"]
STUB = '#!/usr/bin/env bash\necho "%s $*" >> "$STUB_DIR/calls.log"\nexit 0\n'


def _sandbox(tmp_path):
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in COPIED:
        shutil.copy(CORE_SCRIPTS / name, scripts / name)
    for name in ("journal-read.sh", "journal-merge.sh", "journal-add.sh"):
        (scripts / name).write_text(STUB % name, encoding="utf-8", newline="\n")
    (tmp_path / "calls.log").write_text("", encoding="utf-8")
    agent = tmp_path / "agents" / "testagent"
    agent.mkdir(parents=True)
    return scripts, agent


def _env(tmp_path, **extra):
    env = {k: v for k, v in os.environ.items()
           if k not in ("MIND_SID", "MIND_AGENT_DIR", "JOURNAL_VIEW_FILE")}
    env.update(STUB_DIR=str(tmp_path), STORAGE_BACKEND="local", MIND_AGENT="testagent", **extra)
    return env


def _append(scripts, tmp_path, *args, stdin=None, **extra):
    return subprocess.run([BASH, (scripts / "journal-append.sh").as_posix(), *args], input=stdin,
                          capture_output=True, text=True, env=_env(tmp_path, **extra), timeout=60)


def _pages(agent):
    return "".join(f.read_text(encoding="utf-8") for f in sorted(agent.glob("journal/*/*/*.md")))


def test_block_mode_appends_the_titled_section_without_indexing(tmp_path):
    scripts, agent = _sandbox(tmp_path)
    r = _append(scripts, tmp_path, "--block", "Report — 09:15", "--body-file", "-", stdin="Line one\nLine two\n")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "ok: block=Report — 09:15 file=testagent/journal/" in r.stdout
    assert _pages(agent) == "\n## Report — 09:15\nLine one\nLine two\n"
    assert (tmp_path / "calls.log").read_text(encoding="utf-8") == ""  # no index read, merge or add
    body = tmp_path / "body.txt"
    body.write_text("Third\n", encoding="utf-8")
    assert _append(scripts, tmp_path, "--block", "Again", "--body-file", str(body)).returncode == 0
    assert _pages(agent).endswith("\n## Again\nThird\n")


@pytest.mark.parametrize("args,stdin", [
    (["--block", "T"], None),
    (["--body-file", "-"], "x\n"),
    (["--block", "T", "--body-file", "-", "--goal", "g-1"], "x\n"),
    (["--block", "T", "--body-file", "-", "--summary", "s"], "x\n"),
    (["--block", "T", "--body-file", "-", "--line", "Label: text"], "x\n"),
    (["--block", "T", "--body-file", "-", "--entry-kind", "reflection"], "x\n"),
    (["--block", "T", "--body-file", "-"], "  \n\n"),
    (["--block", "T\nU", "--body-file", "-"], "x\n"),
    (["--block", "T", "--body-file", "/nonexistent/body.txt"], None),
])
def test_block_mode_refuses_bad_calls(tmp_path, args, stdin):
    scripts, agent = _sandbox(tmp_path)
    r = _append(scripts, tmp_path, *args, stdin=stdin)
    assert r.returncode == 2, r.stdout + r.stderr
    assert _pages(agent) == ""


def test_goal_mode_still_requires_goal_and_outcome(tmp_path):
    scripts, _ = _sandbox(tmp_path)
    r = _append(scripts, tmp_path, "--summary", "x")
    assert r.returncode == 2 and "--goal and --outcome-class are required" in r.stderr


# --- boot-report journal, end to end through the sandbox writer ----------------------------------------

def _journal_runner(scripts, tmp_path, table, **extra):
    def journal(cmd, stdin):
        cmd = [(scripts / "journal-append.sh").as_posix() if str(c).endswith("journal-append.sh") else c
               for c in cmd]
        p = subprocess.run(cmd, input=stdin, capture_output=True, text=True,
                           env=_env(tmp_path, **extra), timeout=60)
        return p.returncode, p.stdout, p.stderr
    return fake_run(table, journal=journal)


def test_journal_block_lands_once_with_every_label_and_a_second_boot_adds_another(tmp_path):
    scripts, agent = _sandbox(tmp_path)
    (agent / "self.md").write_text("---\nsource: user\n---\nI study the domain. Then more.\n", encoding="utf-8")
    (agent / "developmental-stage.yaml").write_text(
        "overall_stage: exploring\ncurrent_assessment:\n  exploration_budget: 0.85\n", encoding="utf-8")
    run = _journal_runner(scripts, tmp_path, replies(patterns=2))
    rc, msg = br.journal("deepen calibration", "2 (stale node, overdue recurring)", run=run, agent_dir=agent)
    assert rc == 0, msg
    page = _pages(agent)
    assert page.count("\n## Boot — ") == 1
    for label in LABELS:
        assert ("\n" + label + " ") in page, label
    assert "Pipeline: 2 discovered, 1 active, 0 measurement-pending, 3 resolved, 9 archived" in page
    assert "Accuracy: 75.0% overall (12 hypotheses)" in page
    assert "Readiness: 6/6 gates (MATURE)" in page
    assert "Stage: exploring (exploration budget 85%)" in page
    assert "Curriculum: Apprentice (2/5 gates)" in page
    assert "Self: I study the domain." in page
    assert (tmp_path / "calls.log").read_text(encoding="utf-8") == ""
    rc, msg = br.journal("deepen calibration", "2 (stale node, overdue recurring)", run=run, agent_dir=agent)
    assert rc == 0, msg
    assert _pages(agent).count("\n## Boot — ") == 2


def test_a_store_that_cannot_be_read_is_named_in_its_line_and_the_block_still_lands(tmp_path):
    """One unreadable store used to cost the boot its whole journal record."""
    scripts, agent = _sandbox(tmp_path)
    (agent / "self.md").write_text("I study the domain.\n", encoding="utf-8")
    (agent / "developmental-stage.yaml").write_text("- not\n- a mapping\n", encoding="utf-8")
    table = replies()
    table["--counts"] = (1, "", "daemon down")
    rc, msg = br.journal("f", "0 (none)", run=_journal_runner(scripts, tmp_path, table), agent_dir=agent)
    assert rc == 0, msg
    page = _pages(agent)
    line = {ln.split(":", 1)[0]: ln.split(":", 1)[1].strip() for ln in page.splitlines() if ": " in ln}
    assert line["Pipeline"].startswith("unavailable (") and "daemon down" in line["Pipeline"]
    assert line["Accuracy"] == line["Readiness"] == "unavailable"
    assert line["Stage"].startswith("unavailable (developmental-stage.yaml")
    assert line["Focus"] == "f" and line["Self"] == "I study the domain."


def test_stdin_takes_the_two_lines_as_they_are_and_nothing_else(tmp_path, monkeypatch, capsys):
    import io
    scripts, agent = _sandbox(tmp_path)
    run = _journal_runner(scripts, tmp_path, replies())
    monkeypatch.setattr(sys, "stdin", io.StringIO("fix today's $PATH and `cache`\n2 (a, b)\n"))
    assert br.main(["journal", "--stdin"], run=run, agent_dir=agent) == 0, capsys.readouterr().err
    page = _pages(agent)
    assert "\nFocus: fix today's $PATH and `cache`\nAlerts: 2 (a, b)\n" in page
    for text, extra in (("only one\n", []), ("a\nb\nc\n", []), ("a\nb\n", ["--focus", "x"])):
        monkeypatch.setattr(sys, "stdin", io.StringIO(text))
        assert br.main(["journal", "--stdin"] + extra, run=run, agent_dir=agent) == 2
    assert _pages(agent) == page


def test_journal_exits_3_when_the_writer_skips(tmp_path):
    scripts, agent = _sandbox(tmp_path)
    (agent / "sessions" / "s1").mkdir(parents=True)
    (agent / "sessions" / "s1" / "working-memory.yaml").write_text("{}\n", encoding="utf-8")
    run = _journal_runner(scripts, tmp_path, replies(), MIND_SID="s1")
    rc, msg = br.journal("f", "0 (none)", run=run, agent_dir=agent)
    assert rc == 3 and "SKIPPED" in msg
    assert _pages(agent) == ""


@pytest.mark.parametrize("focus,alerts", [("", "0"), ("a\nb", "0"), ("f", "  "), (None, "0")])
def test_journal_refuses_empty_or_multiline_arguments(tmp_path, focus, alerts):
    rc, msg = br.journal(focus, alerts, run=fake_run(replies()), agent_dir=tmp_path)
    assert rc == 2


# --- wiring --------------------------------------------------------------------------------------------

def test_wrapper_follows_the_repo_pattern_and_the_skill_calls_it():
    w = WRAPPER.read_text(encoding="utf-8")
    assert w.startswith("#!/usr/bin/env bash\n") and "set -euo pipefail" in w
    assert 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"' in w and 'cd "$PROJECT_ROOT"' in w
    assert 'source "$CORE_ROOT/scripts/_platform.sh"' in w
    assert 'exec python3 "$CORE_ROOT/scripts/boot-report.py" "$@"' in w
    assert WRAPPER.stat().st_mode & 0o111
    boot = BOOT.read_text(encoding="utf-8")
    step3 = boot[boot.index("## Step 3: Hypothesis Readiness Dashboard"):boot.index("## Step 4:")]
    step11 = boot[boot.index("## Step 11: Journal Entry"):boot.index("## Step 12:")]
    assert "boot-report.sh readiness" in step3 and "| Domain Knowledge | YES/NO |" not in step3
    assert "boot-report.sh journal --stdin" in step11 and "Pipeline: {N}" not in step11


def test_cli_help_runs():
    p = subprocess.run([sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True)
    assert p.returncode == 0 and "readiness" in p.stdout and "journal" in p.stdout
