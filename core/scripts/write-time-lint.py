#!/usr/bin/env python3
"""PostToolUse lint: three rules that lived only in prose, checked when their file is written.

Runs after Write, Edit and MultiEdit (g-306-795). It never blocks: when a rule is broken
it adds a note to the model's context, and it always exits 0.

* A skill's SKILL.md in this project: the front-matter `description` must stay within
  1024 characters, the Agent Skills limit (the skill list cuts a longer one). The rule is
  skill-structure-gate.py's `description_length` check, called here, so this hook and
  verify-learning give the same answer.
* An agent's self.md: `last_update_trigger` must be one line naming what prompted THIS
  change, with no inline `PRIOR:` chain (.claude/rules/self-front-matter-hygiene.md).
  TRIGGER_MAX is this hook's reading of "one sentence": the longest trigger on disk was
  177 characters when it was set (2026-12-19).
* A plan file, `<Claude config dir>/plans/<name>.md`: it should carry an
  `## Original request` section quoting the user's ask. plan-completion-reminder.py tells
  the model to answer that request once the plan is done; this checks, while the plan is
  being written, that the section is there. It is not checked at ExitPlanMode: that tool
  takes no plan text, and no transcript on the box this was built on held an ExitPlanMode
  result, so the shape of that hook payload could not be read.

The registry starts this script only for paths its path_needles match. `rule_for` decides on
the text those needles read (path_scope.canonical_path) with patterns no wider than theirs,
so the dispatcher never leaves out a write this has something to say about
(test_hook_dispatch_path_needles.py proves it over a corpus of spellings).

Output: hookSpecificOutput.additionalContext per Claude Code's PostToolUse contract.
Empty stdout and exit 0 mean there is nothing to say. Fails open on any error.
"""
import importlib.util
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _paths import AGENTS_PARENT_DIR, PROJECT_ROOT  # noqa: E402
from _skill_md import _FRONT_MATTER_RE, parse_front_matter  # noqa: E402
from path_scope import canonical_path  # noqa: E402

TRIGGER_MAX = 400
SKILLS_DIR = Path(PROJECT_ROOT) / ".claude" / "skills"
# Each is matched against canonical_path() text, as the registry's path_needles are, and is no wider than its needle.
_SKILL = re.compile(r"(?:^|/)\.claude/skills/[^/]+/skill\.md$")
_SELF = re.compile(r"(?:^|/)" + re.escape(canonical_path(Path(AGENTS_PARENT_DIR).name)) + r"/[^/]+/self\.md$")
_PLAN = re.compile(r"(?:^|/)\.claude[^/]*/plans/[^/]+\.md$")
_TRIGGER = re.compile(r"^last_update_trigger:[ \t]*(.*?)(?=^\S|\Z)", re.DOTALL | re.MULTILINE)
_BLOCK_INDICATOR = re.compile(r"^[>|][-+0-9]*$")
_PRIOR = re.compile(r"\bPRIOR:")
_ANCHOR = re.compile(r"^#{1,6}[ \t]*original request\b", re.IGNORECASE | re.MULTILINE)


def _same_dir(a: Path, b: Path) -> bool:
    return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))


def _gate():
    spec = importlib.util.spec_from_file_location("skill_structure_gate", HERE / "skill-structure-gate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _skill_notes(path: Path, gate=None) -> list:
    gate = gate or _gate()
    found = gate._check_description_length(
        path.parent.name, parse_front_matter(path), lambda: gate._head_description_len(path))
    return [v["detail"] + ". Shorten it to what the skill does and when to use it." for v in found]


def _joined(parts: list) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def _self_notes(text: str) -> list:
    front = _FRONT_MATTER_RE.match(text)
    found = _TRIGGER.search(front.group(1) + "\n") if front else None
    if not found:
        return []
    lines = [line.strip() for line in found.group(1).splitlines() if line.strip()]
    if lines and _BLOCK_INDICATOR.match(lines[0]):
        lines = lines[1:]
    value = " ".join(lines).strip("'\" ")
    problems = []
    if len(lines) > 1:
        problems.append(f"spans {len(lines)} lines")
    if len(value) > TRIGGER_MAX:
        problems.append(f"is {len(value)} characters")
    if _PRIOR.search(value):
        problems.append("carries a PRIOR: chain")
    if not problems:
        return []
    return [f"last_update_trigger {_joined(problems)}. Keep it to one line naming what prompted "
            f"THIS change, at most {TRIGGER_MAX} characters; the history lives in "
            "previous_revision_id, git and the journal (.claude/rules/self-front-matter-hygiene.md)."]


def _plan_notes(text: str) -> list:
    if not text.strip() or _ANCHOR.search(text):
        return []
    return ["this plan has no `## Original request` section. Add one that quotes the user's ask "
            "word for word: the closing answer is checked against it (plan-completion-reminder.py)."]


def _absolute(file_path: str) -> Path:
    path = Path(file_path.replace("\\", "/"))
    return path if path.is_absolute() else Path(PROJECT_ROOT) / path


def rule_for(file_path: str):
    """The rule that covers a written path: "skill", "self", "plan" or None. Decided on the canonical text the
    registry's path_needles read; a skill must also sit in this project's skills directory, both sides resolved."""
    text = canonical_path(file_path)
    if _SKILL.search(text) and _same_dir(_absolute(file_path).parent.parent, SKILLS_DIR):
        return "skill"
    if _SELF.search(text):
        return "self"
    if _PLAN.search(text):
        return "plan"
    return None


def notes_for(file_path: str) -> list:
    """The notes for one written file: [] when none of the three rules covers it, or none is broken."""
    rule, path = rule_for(file_path), _absolute(file_path)
    if rule is None or not path.is_file():
        return []
    if rule == "skill":
        return _skill_notes(path)
    text = path.read_text(encoding="utf-8", errors="replace")
    return _self_notes(text) if rule == "self" else _plan_notes(text)


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "null")
    except Exception:
        return 0
    tool_input = payload.get("tool_input") if isinstance(payload, dict) else None
    file_path = tool_input.get("file_path") if isinstance(tool_input, dict) else None
    if not isinstance(file_path, str) or not file_path:
        return 0
    notes = notes_for(file_path)
    if notes:
        text = "\n".join(f"[write-time-lint] {file_path}: {note}" for note in notes)
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                                 "additionalContext": text}}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
