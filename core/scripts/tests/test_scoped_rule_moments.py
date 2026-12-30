"""A rule that left the always-loaded text still reaches a Mind at its moment.

``paths:`` takes a rule out of what Claude Code sends on every call and loads it when a
matching file is touched (core/config/conventions/rules-loading.md). A glob that matches
nothing is dropped silently, and a decision that touches no file has no glob at all, so
for each rule below these tests hold the thing that carries it instead.
"""

from __future__ import annotations

import fnmatch
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[3]
RULES = REPO / ".claude" / "rules"
GATE = REPO / "core" / "scripts" / "git-pull-rebase-gate.py"

# Read in the first minutes of nearly every session: a glob that matches one of these puts
# the rule back for the whole session, and scoping it saved nothing.
READ_EVERY_SESSION = [
    "CLAUDE.md",
    "core/config/modes/autonomous.md",
    "core/config/modes/assistant.md",
    ".claude/skills/aspirations/SKILL.md",
    ".claude/skills/aspirations-execute/SKILL.md",
    ".claude/skills/boot/SKILL.md",
    ".claude/skills/prime/SKILL.md",
    ".claude/skills/respond/SKILL.md",
    ".claude/skills/worker-loop/SKILL.md",
]


def _front_matter(name: str) -> dict:
    path = RULES / f"{name}.md"
    if not path.is_file():
        pytest.skip(f"{name} is not on this deployment")
    return yaml.safe_load(path.read_text(encoding="utf-8").split("---", 2)[1])


def _globs(name: str) -> list[str]:
    globs = _front_matter(name).get("paths")
    if not globs:
        pytest.skip(f"{name} is always loaded on this deployment")
    return globs


def _matches(glob: str, files: list[str], tmp_path: Path) -> list[str]:
    """The files a glob matches, by git's own ignore matcher: the semantics the loader uses."""
    if not (tmp_path / ".git").is_dir():
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".git" / "info").mkdir(exist_ok=True)
    (tmp_path / ".git" / "info" / "exclude").write_text(glob + "\n", encoding="utf-8")
    proc = subprocess.run(
        ["git", "-C", str(tmp_path), "check-ignore", "--no-index", "--stdin"],
        input="\n".join(files).encode("utf-8"), capture_output=True,  # bytes: text mode sends \r\n on Windows
    )
    assert proc.returncode in (0, 1), proc.stderr  # 1 = nothing matched
    return proc.stdout.decode("utf-8").splitlines()


@pytest.mark.parametrize("name", ["git-pull-rebase", "promotion-cycle"])
def test_every_glob_finds_its_files_and_none_is_read_by_every_session(name: str, tmp_path: Path) -> None:
    globs = _globs(name)
    tracked = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "core", ".claude", "CLAUDE.md"],
        capture_output=True, text=True, check=True,
    ).stdout.splitlines()
    assert set(READ_EVERY_SESSION) <= set(tracked)
    for glob in globs:
        found = _matches(glob, tracked, tmp_path)
        assert found, f"{name}: {glob!r} matches no file, so it never loads the rule"
        assert not set(found) & set(READ_EVERY_SESSION), f"{name}: {glob!r} loads the rule in every session"


# ── git-pull-rebase: the refusal is the rule ──────────────────────────────

def _gate(command: str, ledger: Path) -> str:
    """The refusal's text, or "" when the command passes."""
    proc = subprocess.run(
        [sys.executable, str(GATE)],
        input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}),
        capture_output=True, text=True, timeout=60,
        env={"PATH": "/usr/bin:/bin", "GIT_PULL_REBASE_LEDGER": str(ledger)},
    )
    assert proc.returncode == 0, proc.stderr
    if not proc.stdout.strip():
        return ""
    return json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecisionReason"]


@pytest.mark.parametrize("command", [
    "git rebase origin/main",
    "git pull --rebase",
    "git config pull.rebase true",  # the config write itself, before any pull
    "git rebase --abort",
    "git rebase --quit",
])
def test_the_refusal_carries_everything_the_rule_tells_a_body_to_do(command: str, tmp_path: Path) -> None:
    said = _gate(command, tmp_path / "ledger.jsonl")
    for words in (
        "bash core/scripts/worker-own-merge.sh start",
        "plain `git pull` (merge mode, the repo default) is safe",
        "The same start clears it, keeps HEAD and the working tree as they are",
        "NEVER --abort",
        'GIT_PULL_REBASE_OVERRIDE="<why>" in front passes this gate',
        "every carrier push is refused",  # why
        "git-pull-rebase-overrides.jsonl",  # the audit trail
    ):
        assert words in said, f"{command!r}: the refusal no longer says {words!r}"


def test_what_the_refusal_offers_is_let_through(tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    assert _gate("bash core/scripts/worker-own-merge.sh start", ledger) == ""
    assert _gate("git pull", ledger) == ""
    assert not ledger.exists()
    assert _gate('GIT_PULL_REBASE_OVERRIDE="a genuine exception" git config pull.rebase true', ledger) == ""
    assert "a genuine exception" in ledger.read_text(encoding="utf-8")


def _denied_by_settings(command: str) -> list[str]:
    """The settings.json deny entries that refuse a command. A deny entry matches past any
    leading VAR=value (code.claude.com/docs/en/permissions, "Wrappers"), so an override in
    front of a denied command does not save it."""
    deny = json.loads((REPO / ".claude" / "settings.json").read_text(encoding="utf-8"))["permissions"]["deny"]
    bare = re.sub(r'^(?:[A-Za-z_]\w*=(?:"[^"]*"|\S*)\s+)+', "", command.strip())
    return [d for d in deny if d.startswith("Bash(") and fnmatch.fnmatchcase(bare, d[len("Bash("):-1])]


def test_no_command_the_refusal_prints_is_on_the_deny_list(tmp_path: Path) -> None:
    """The refusal once offered `GIT_PULL_REBASE_OVERRIDE="<why>" git rebase --quit`: past the
    gate, and then refused by the deny list, which left a Body mid-rebase with no way out."""
    assert _denied_by_settings('GIT_PULL_REBASE_OVERRIDE="<why>" git rebase --quit')  # the matcher sees it
    # After "The safe path is": what comes before quotes the command it refused.
    said = _gate("git rebase --quit", tmp_path / "ledger.jsonl").partition("The safe path is")[2]
    printed = [ln.strip() for ln in said.splitlines() if re.match(r"  +(\w+=|git |bash )", ln)]
    assert "bash core/scripts/worker-own-merge.sh start" in printed
    for command in printed:
        assert not _denied_by_settings(command), f"the refusal offers {command!r}, which settings.json denies"


# ── promotion-cycle: the decisions that touch no file ─────────────────────

def test_the_promotion_decisions_without_a_file_stay_in_the_always_loaded_text() -> None:
    _globs("promotion-cycle")  # skips where the rule itself is always loaded
    text = (REPO / "CLAUDE.md").read_text(encoding="utf-8")
    start = text.index("**Framework changes start at the dev source**")
    said = text[start:text.index("\n\n", start)]
    for words in (
        "only by the promotion train, one stage at a time",
        "never edit framework files or file framework work there directly",
        'no one-off "promote X" goal',
        "Infrastructure changes inside already-authorized accounts need no sign-off",
        "a heads-up, never a block",
        "Read `.claude/rules/promotion-cycle.md` before promoting",
    ):
        assert words in said


# ── perception-reaction: no file marks its moment ─────────────────────────

def test_the_perception_rule_stays_always_loaded_on_both_runtimes() -> None:
    meta = _front_matter("perception-reaction")
    assert "paths" not in meta, "a perception touches no file, so a scoped rule would not arrive with it"
    assert meta.get("alwaysApply") is True
    assert re.search(r"^# Reacting To A Perception", (RULES / "perception-reaction.md").read_text(encoding="utf-8"), re.M)
