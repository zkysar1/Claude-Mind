"""Tripwires for the retired reply-to-close path (, guard-5063).

The owner rejected reply-to-close permanently on 2026-08-25: inbound mail may
FILE a goal and must never CLOSE one. Until g-353-101 the relay-inbox-directives
skill still imported two modules and ran their apply function on every from-user
reply. This file pins the new invariant at the two places it can break:

  - THE SKILL has no step that applies a reply, and none of its fenced commands
    can change the status or participants of an existing goal. A from-user reply
    reading "done <goal-id>" therefore reaches Step 4 as ordinary correspondence
    and leaves that goal untouched (guard-5063).
  - THE CODE has no module that could apply one: the retired files are gone and
    nothing imports them (g-353-101).

Only fenced blocks are scanned for commands, because prose cannot execute
(rb-7962). The importer scan skips this file, which names what it forbids.

Each scanner is shown to fire on a copy of the pre-retirement text (guard-2421):
a tripwire that has never been seen to trip would pass on an empty skill too.
The retired files, by name, so a reader can recover them from git:
core/scripts/reply_to_close.py, core/scripts/reply_to_close_apply.py and
core/scripts/tests/test_reply_to_close.py.
"""
import importlib.util
import re
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
ROOT = SCRIPT_DIR.parent.parent
SKILL = ROOT / ".claude" / "skills" / "relay-inbox-directives" / "SKILL.md"
# Steps 2 to 6, Step 4 among them, load on demand from this file (moved 2026-12-18),
# kept beside the forged SKILL.md so its domain text stays out of core/config ().
SKILL_STEPS = SKILL.parent / "relay-inbox-per-manifest-steps.md"

RETIRED_FILES = (
    "core/scripts/reply_to_close.py",
    "core/scripts/reply_to_close_apply.py",
    "core/scripts/tests/test_reply_to_close.py",
)
RETIRED_MODULES = ("reply_to_close", "reply_to_close_apply")
APPLY_CALL = "apply_decision"
CLOSED_TERM = "closed_by_reply"

# A script that rewrites an existing goal: status, participants, claim or release.
_GOAL_MUTATORS = re.compile(
    r"\baspirations-(?:update-goal|update|complete-by|complete-intent|complete"
    r"|release|claim|retire)\.sh\b")

# The pre-retirement Step 3.5 block, trimmed to the lines that made it live.
_PRE_RETIREMENT_FENCE = (
    "```\n"
    "Bash: py -3 -c \"\n"
    "import sys; sys.path.insert(0,'core/scripts')\n"
    "import json, reply_to_close as rtc, reply_to_close_apply as app\n"
    "d = rtc.decide(verified_sender=True, sender='{from}', new_slice=new)\n"
    "r = app.apply_decision(d, dry_run=False)\n"
    "\"\n"
    "```\n"
)


def _fences(text):
    """Bodies of the ``` fenced blocks: the only regions of a skill that execute."""
    return re.findall(r"^```[^\n]*\n(.*?)^```", text, re.S | re.M)


def _skill_findings(text):
    """What in a relay skill text could apply a reply to an existing goal."""
    found = []
    for token in RETIRED_MODULES + (APPLY_CALL, CLOSED_TERM):
        if token in text:
            found.append("names %s" % token)
    if re.search(r"^## Step 3\.5\b", text, re.M):
        found.append("keeps a Step 3.5 section")
    for body in _fences(text):
        for ln in body.splitlines():
            if _GOAL_MUTATORS.search(ln):
                found.append("fenced command rewrites a goal: %s" % ln.strip())
    return found


def _importers(root, skip=()):
    """Executable surfaces under `root` that import or call the retired modules."""
    wiring = re.compile(
        r"\b(?:import|from)\s+(?:%s)\b|\breply_to_close_apply\b|\b%s\b"
        % ("|".join(RETIRED_MODULES), APPLY_CALL))
    surfaces = list((root / "core" / "scripts").rglob("*.py"))
    surfaces += list((root / "core" / "scripts").rglob("*.sh"))
    surfaces += list((root / "mind_api" / "src").rglob("*.py"))
    surfaces += list((root / ".claude" / "skills").rglob("SKILL.md"))
    surfaces += list((root / ".claude" / "skills").rglob("relay-inbox-per-manifest-steps.md"))
    hits = []
    for path in sorted(surfaces):
        if path.name in skip:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if wiring.search(text):
            hits.append(path.relative_to(root).as_posix())
    return hits


def test_scanner_fires_on_the_pre_retirement_step():
    """Positive control: the skill scanner flags the block this goal removed."""
    found = _skill_findings("## Step 3.5: REPLY-TO-CLOSE\n\n" + _PRE_RETIREMENT_FENCE)
    assert "keeps a Step 3.5 section" in found, found
    assert "names reply_to_close" in found, found
    assert "names " + APPLY_CALL in found, found


def test_scanner_fires_on_a_fenced_goal_rewrite():
    text = "```\nBash: bash core/scripts/aspirations-update-goal.sh --source world g-1 status completed\n```\n"
    assert _skill_findings(text), "a fenced status write was not flagged"
    prose = "A plain `aspirations-update-goal.sh` write REPLACES the field.\n"
    assert _skill_findings(prose) == [], "prose naming a script is not a command"


def test_relay_skill_cannot_apply_a_reply_to_an_existing_goal():
    """A from-user 'done <goal-id>' reply reaches Step 4 and changes no goal.

    The skill is the only consumer of an inbound reply. With the apply step gone
    and no fenced command able to rewrite an existing goal, the reply can only be
    filed as a new goal or routed to its owner with an appended note.
    """
    if not SKILL.is_file():
        pytest.skip("relay-inbox-directives is a forged domain skill; a seed plant does not ship it")
    text = SKILL.read_text(encoding="utf-8")
    if SKILL_STEPS.is_file():
        text += "\n" + SKILL_STEPS.read_text(encoding="utf-8")
    assert _skill_findings(text) == [], (
        "relay-inbox-directives can apply a reply to an existing goal again. "
        "The owner rejected that permanently on 2026-08-25 (guard-5063): inbound "
        "mail FILES goals and never CLOSES one. Findings: %s" % _skill_findings(text))
    # Not vacuous: the skill still reaches the filing step it hands replies to.
    assert re.search(r"^## Step 4: FILE one goal per manifest", text, re.M)
    assert "aspirations-add-goal.sh" in "\n".join(_fences(text))


def test_importer_scan_fires_on_a_wired_file(tmp_path):
    """Positive control: a file importing a retired module is found."""
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "wired.py").write_text("import reply_to_close as rtc\n", encoding="utf-8")
    (scripts / "clean.py").write_text("import json\n", encoding="utf-8")
    assert _importers(tmp_path) == ["core/scripts/wired.py"]


def test_retired_files_are_gone_and_nothing_imports_them():
    for rel in RETIRED_FILES:
        assert not (ROOT / rel).exists(), (
            "%s is back. The reply-to-close path was retired by g-353-101 "
            "(guard-5063); recover the old text from git, do not restore it." % rel)
    if str(SCRIPT_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPT_DIR))
    for mod in RETIRED_MODULES:
        assert importlib.util.find_spec(mod) is None, (
            "the old Step 3.5 snippet could import %s again" % mod)
    assert _importers(ROOT, skip=(Path(__file__).name,)) == []
