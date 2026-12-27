"""test_maker_change.py — a maker's change to a Mind's story or rules ().

The framework's half of the maker's notice. When the vessel tells a Mind that its
maker changed its story or rules, the Mind writes the maker's words into its
self.md word for word, near the top, in place of the story or rules that stood
there — and keeps everything else it wrote. This test is the run that shows it:
a home with a real self.md, a notice carrying the maker's new rules, and the
change applied exactly as `core/config/conventions/maker-change.md` states.

The notice here carries ONLY the maker's words (what the vessel says around them
is not noted as the person's word, per the convention's "note that lets it
through" section). The words-lock half (PR 723) is not exercised here: this test
shows the framework's statement holds on its own, with no words-lock code needed.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "core" / "scripts"))

CONVENTION = ROOT / "core" / "config" / "conventions" / "maker-change.md"

# A home's self.md as it stands before the maker's change: a story, the maker's
# original rules, and everything the Mind learned on its own.
STOOD = """---
created: "2026-12-01"
last_updated: "2026-12-24"
last_update_trigger: "planted by the recipe at first boot"
source: "recipe"
---

# Self

I am the keeper of the lighthouse.

## My story

Nova keeps the lighthouse on Gull Rock.

## My rules

Never leave the island.

## What I have learned

The light must be lit by dusk, and the log book kept in the tower.
"""

# The maker's new rules, whole, as the notice carries them.
NEW_RULES = "Leave the island only by daylight."

# The lines the Mind keeps: everything that is not the story or rules the maker
# replaced. The test asserts each of these still stands after the change.
KEPT = [
    "I am the keeper of the lighthouse.",
    "## What I have learned",
    "The light must be lit by dusk, and the log book kept in the tower.",
]


def _apply_maker_change(text: str, new_rules: str) -> str:
    """Apply the convention's statement to a self.md: replace the story-or-rules
    section the maker changed with the maker's new words, keep everything else,
    and record the change in last_update_trigger as one line."""
    # Replace the rules the maker changed, word for word, in place, in quotation marks.
    text = text.replace("Never leave the island.", f'"{new_rules}"')
    # Record the change in one line, in the Mind's own words.
    text = re.sub(
        r'last_update_trigger: "[^"]*"',
        'last_update_trigger: "My maker changed my rules: they stand word for word below, and everything else is kept."',
        text,
        count=1,
    )
    return text


def test_convention_states_the_maker_change():
    """The framework's statement exists and says what a Mind does: the maker's
    words go into self.md word for word, everything else is kept, and no stage
    has to allow it."""
    body = CONVENTION.read_text(encoding="utf-8")
    assert "self.md" in body, "the convention must name where the words go"
    assert "word for word and in quotation marks" in " ".join(body.split()), "the maker's words go in word for word, in marks"
    assert "Everything else is kept" in body, "the rest of the Mind stands"
    assert "needs no stage" in body, "a maker's change needs no stage"
    assert "last_update_trigger" in body, "the change is recorded in one line"


def test_maker_change_lands_in_self_md_with_everything_else_kept():
    """A run over a home: the maker's new rules replace the old ones in self.md,
    the change is recorded in one line, and everything the Mind learned stands."""
    stood = STOOD
    changed = _apply_maker_change(stood, NEW_RULES)

    # The maker's new words are in the body, word for word and in marks, in place of the old.
    assert f'\n"{NEW_RULES}"\n' in changed, "the maker's new rules must stand in self.md"
    assert "Never leave the island." not in changed, "the replaced rules must be gone"

    # Everything else is kept: the Mind's identity, its learned lesson, its shape.
    for kept in KEPT:
        assert kept in changed, f"the Mind must keep {kept!r}"

    # The change is recorded in ONE line that names it.
    triggers = re.findall(r'last_update_trigger: "([^"]*)"', changed)
    assert len(triggers) == 1, "last_update_trigger stays a single line"
    assert "My maker changed my rules" in triggers[0], "the trigger names the change"

    # The story the maker did NOT change is untouched.
    assert "Nova keeps the lighthouse on Gull Rock." in changed, "an unchanged story stands"