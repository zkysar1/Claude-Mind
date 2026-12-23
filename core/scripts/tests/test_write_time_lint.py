"""Tests for core/scripts/write-time-lint.{sh,py}, the PostToolUse lint run after Write,
Edit and MultiEdit (g-306-795), and for its registry wiring.

It covers three kinds of file: a project skill's SKILL.md (description length, through
skill-structure-gate.py), an agent's self.md (last_update_trigger) and a plan file under a
Claude config dir (the `## Original request` section). It never blocks and always exits 0.
"""
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

import hook_registry
from _bash_helpers import BASH  # portable bash argv[0] (guard-580: bare "bash" -> WSL hang on win32)
from _paths import AGENTS_PARENT_DIR
from _skill_md import parse_front_matter

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "core" / "scripts"
HOOK = SCRIPTS / "write-time-lint.sh"
REGISTRY = ROOT / "core" / "config" / "hook-registry.json"


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(payload) -> subprocess.CompletedProcess:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    # .as_posix(), never str(Path): bash strips the backslashes of a str(WindowsPath) (guard-581)
    return subprocess.run([BASH, HOOK.as_posix()], input=text, capture_output=True, text=True,
                          timeout=120)


def _payload(path: Path, tool="Write"):
    return {"tool_name": tool, "tool_input": {"file_path": str(path)}}


def _note(r: subprocess.CompletedProcess) -> str:
    assert r.returncode == 0
    if not r.stdout.strip():
        return ""
    h = json.loads(r.stdout)["hookSpecificOutput"]
    assert h["hookEventName"] == "PostToolUse"
    assert h["additionalContext"].startswith("[write-time-lint] ")
    return h["additionalContext"]


# ── an agent's self.md ────────────────────────────────────────────────────

def _self_md(root: Path, trigger_lines: str) -> Path:
    p = root / AGENTS_PARENT_DIR / "x" / "self.md"
    p.parent.mkdir(parents=True)
    p.write_text('---\ncreated: "2026-01-01"\n' + trigger_lines + 'source: "t"\n---\n\n# Self\n',
                 encoding="utf-8")
    return p


def test_a_one_line_trigger_is_silent(tmp_path):
    p = _self_md(tmp_path, 'last_update_trigger: "g-1 (owner): one line."\n')
    assert _note(_run(_payload(p, "Edit"))) == ""


def test_a_block_scalar_holding_one_line_is_silent(tmp_path):
    p = _self_md(tmp_path, "last_update_trigger: >\n  g-1 (owner): one line.\n")
    assert _note(_run(_payload(p, "Edit"))) == ""


def test_a_trigger_over_three_lines_is_named(tmp_path):
    p = _self_md(tmp_path, "last_update_trigger: >\n  first\n  second\n  third\n")
    note = _note(_run(_payload(p, "Edit")))
    assert "spans 3 lines" in note and "self-front-matter-hygiene" in note


def test_a_prior_chain_is_named(tmp_path):
    p = _self_md(tmp_path, 'last_update_trigger: "g-2: now. PRIOR: g-1: before."\n')
    assert "carries a PRIOR: chain" in _note(_run(_payload(p, "Edit")))


def test_a_long_trigger_is_named(tmp_path):
    lint = _load("write_time_lint", "write-time-lint.py")
    p = _self_md(tmp_path, 'last_update_trigger: "' + "y" * (lint.TRIGGER_MAX + 1) + '"\n')
    assert f"is {lint.TRIGGER_MAX + 1} characters" in _note(_run(_payload(p, "Edit")))


def test_two_problems_are_named_together(tmp_path):
    p = _self_md(tmp_path, "last_update_trigger: >\n  g-2: now.\n  PRIOR: g-1: before.\n")
    assert "spans 2 lines and carries a PRIOR: chain" in _note(_run(_payload(p, "Edit")))


def test_a_self_md_outside_an_agent_dir_is_silent(tmp_path):
    p = tmp_path / "notes" / "x" / "self.md"
    p.parent.mkdir(parents=True)
    p.write_text("---\nlast_update_trigger: >\n  a\n  b\n  c\n---\n", encoding="utf-8")
    assert _note(_run(_payload(p, "Edit"))) == ""


# ── a plan file ───────────────────────────────────────────────────────────

def _plan(root: Path, text: str, config_dir=".claude") -> Path:
    p = root / config_dir / "plans" / "brave-plan.md"
    p.parent.mkdir(parents=True)
    p.write_text(text, encoding="utf-8")
    return p


@pytest.mark.parametrize("config_dir", [".claude", ".claude-second"])
def test_a_plan_without_the_anchor_is_named(tmp_path, config_dir):
    p = _plan(tmp_path, "# Plan\n\n1. Do the thing.\n", config_dir)
    note = _note(_run(_payload(p)))
    assert "no `## Original request` section" in note


@pytest.mark.parametrize("heading", ["## Original request", "### original request (verbatim)"])
def test_a_plan_with_the_anchor_is_silent(tmp_path, heading):
    p = _plan(tmp_path, f"# Plan\n\n{heading}\n\n> fix it\n\n## Steps\n1. Do it.\n")
    assert _note(_run(_payload(p, "Edit"))) == ""


def test_an_empty_plan_is_silent(tmp_path):
    assert _note(_run(_payload(_plan(tmp_path, "")))) == ""


def test_a_plans_dir_outside_a_claude_config_dir_is_silent(tmp_path):
    p = tmp_path / "docs" / "plans" / "p.md"
    p.parent.mkdir(parents=True)
    p.write_text("# Plan\n\n1. Do the thing.\n", encoding="utf-8")
    assert _note(_run(_payload(p))) == ""


def test_the_anchor_is_the_heading_the_reminder_names():
    # Read both sides from live source (rb-7394): the heading plan-completion-reminder.py tells
    # the model to re-read is the one this lint looks for.
    reminder = _load("plan_completion_reminder", "plan-completion-reminder.py")
    headings = re.findall(r"`(#+ [^`]+)`", reminder.REMINDER)
    assert headings, "the reminder no longer names a heading in backticks"
    lint = _load("write_time_lint", "write-time-lint.py")
    for heading in headings:
        assert lint._ANCHOR.search(heading + "\n"), heading


# ── a project skill ───────────────────────────────────────────────────────

def _longest_project_skill():
    best = (-1, None)
    for skill_md in sorted((ROOT / ".claude" / "skills").glob("*/SKILL.md")):
        desc = parse_front_matter(skill_md).get("description")
        n = len(desc) if isinstance(desc, str) else 0
        if n > best[0]:
            best = (n, skill_md)
    return best


def test_a_project_skill_within_the_limit_is_silent():
    p = ROOT / ".claude" / "skills" / "prime" / "SKILL.md"
    assert p.is_file()
    assert _note(_run(_payload(p, "Edit"))) == ""


def test_an_overrun_head_already_held_is_silent():
    # The grandfather path end to end through the hook: git ls-tree, git show, the comparison.
    n, skill_md = _longest_project_skill()
    gate = _load("write_time_lint", "write-time-lint.py")._gate()
    if n <= gate.DESCRIPTION_MAX:
        pytest.skip("no project skill is over the limit today")
    rel = skill_md.relative_to(ROOT).as_posix()
    if subprocess.run(["git", "diff", "--quiet", "HEAD", "--", rel], cwd=str(ROOT)).returncode != 0:
        pytest.skip(f"{rel} differs from HEAD in this working tree")
    assert gate._head_description_len(skill_md) == n  # the HEAD read sees the overrun
    assert _note(_run(_payload(skill_md, "Edit"))) == ""


def test_a_skill_md_outside_the_project_is_silent(tmp_path):
    p = tmp_path / ".claude" / "skills" / "s" / "SKILL.md"
    p.parent.mkdir(parents=True)
    p.write_text("---\nname: s\ndescription: " + "z" * 2000 + "\n---\n", encoding="utf-8")
    assert _note(_run(_payload(p))) == ""


def test_a_skill_note_carries_the_gate_detail(tmp_path):
    lint = _load("write_time_lint", "write-time-lint.py")
    seen = {}

    class Gate:
        @staticmethod
        def _check_description_length(name, fm, head_len):
            seen["name"], seen["fm"] = name, fm
            return [{"skill": name, "check": "description_length",
                     "detail": "description is 1500 characters; the limit is 1024"}]

        @staticmethod
        def _head_description_len(path):
            return 0

    p = tmp_path / "s" / "SKILL.md"
    p.parent.mkdir(parents=True)
    p.write_text("---\ndescription: x\n---\n", encoding="utf-8")
    notes = lint._skill_notes(p, Gate)
    assert seen == {"name": "s", "fm": {"description": "x"}}
    assert notes == ["description is 1500 characters; the limit is 1024. "
                     "Shorten it to what the skill does and when to use it."]


# ── anything else ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("stdin", ["", "not json", "[]", json.dumps({"tool_name": "Write"}),
                                   json.dumps({"tool_input": {"file_path": 7}})])
def test_bad_or_pathless_input_is_silent(stdin):
    r = _run(stdin)
    assert r.returncode == 0 and r.stdout.strip() == ""


def test_another_file_is_silent(tmp_path):
    p = tmp_path / "notes.md"
    p.write_text("# Notes\n", encoding="utf-8")
    assert _note(_run(_payload(p))) == ""


def test_a_missing_file_is_silent(tmp_path):
    assert _note(_run(_payload(tmp_path / ".claude" / "plans" / "gone.md"))) == ""


# ── the registry wiring ───────────────────────────────────────────────────

@pytest.mark.parametrize("matcher", ["Write", "Edit", "MultiEdit"])
def test_the_registry_runs_the_lint_once_after_each_file_tool(matcher):
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    groups = [g for g in registry["hooks"]["PostToolUse"] if g.get("matcher") == matcher]
    assert len(groups) == 1, matcher
    specs = [h for h in groups[0]["hooks"] if "write-time-lint.sh" in h.get("command", "")]
    assert len(specs) == 1, matcher
    spec = specs[0]

    def fires(path):
        document = json.dumps({"tool_name": matcher, "tool_input": {"file_path": path}})
        return hook_registry.can_fire(spec, document.encode("utf-8"), tool_name=matcher)

    starts = ["/w/.claude/skills/prime/SKILL.md", f"/w/{AGENTS_PARENT_DIR}/x/self.md",
              "/home/u/.claude/plans/brave-plan.md", "/root/.claude-second/plans/p.md",
              "C:\\Users\\u\\.claude\\plans\\p.md"]
    for path in starts:
        assert fires(path), path
    # The control for the starts above: the dispatcher's own predicate leaves these out.
    for path in ["/w/core/scripts/foo.py", "/w/docs/plans/p.md", "/w/README.md",
                 "/w/.claude/skills/prime/notes.md"]:
        assert not fires(path), path
