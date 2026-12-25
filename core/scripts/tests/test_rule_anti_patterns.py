"""The anti-pattern examples moved out of the always-loaded rules stay covered.

``core/config/rule-anti-patterns.md`` holds examples that stood in the
``## Anti-patterns`` lists of always-loaded rules. Each names, on a ``Held by:``
line, the sentence of the rule that still carries its duty. A later trim that
drops such a sentence would leave the duty only in a file nothing loads by
default: these tests make that trim fail.
"""

import pathlib
import re

import pytest

REPO = pathlib.Path(__file__).resolve().parents[3]
EXAMPLES = REPO / "core" / "config" / "rule-anti-patterns.md"
RULES = REPO / ".claude" / "rules"
POINTER = "core/config/rule-anti-patterns.md"

_ENTRY = re.compile(r'^- (?P<bullet>.*?)\n  Held by: "(?P<held>[^\n]*)"$', re.S | re.M)


def _flat(text: str) -> str:
    return " ".join(text.split())


def parse(text: str) -> dict:
    """``{rule file name: [(bullet, held-by sentence), ...]}``, whitespace flattened."""
    out = {}
    for section in re.split(r"(?m)^## ", text)[1:]:
        name, _, body = section.partition("\n")
        entries = [(_flat(m["bullet"]), _flat(m["held"])) for m in _ENTRY.finditer(body)]
        # An entry whose Held-by line is missing would be swallowed by the next one.
        assert len(entries) == len(re.findall(r"(?m)^- ", body)), f"{name}: a bullet has no Held by line"
        out[name.strip()] = entries
    return out


def problems(name: str, entries: list, rule_text: str) -> list:
    """What is wrong between one rule's text and its moved examples."""
    flat = _flat(rule_text)
    found = [f"{name} no longer says: {held}" for _, held in entries if held not in flat]
    found += [f"{name} still holds the moved example: {b}" for b, _ in entries if b in flat]
    if POINTER not in flat:
        found.append(f"{name} does not point at {POINTER}")
    return found


SECTIONS = parse(EXAMPLES.read_text(encoding="utf-8"))


def test_the_file_holds_examples():
    assert SECTIONS and all(SECTIONS.values())


@pytest.mark.parametrize("name", sorted(SECTIONS))
def test_the_rule_still_carries_every_moved_duty(name):
    rule = (RULES / name).read_text(encoding="utf-8")
    assert problems(name, SECTIONS[name], rule) == []


def test_every_rule_that_points_here_has_a_section():
    pointing = {p.name for p in RULES.glob("*.md") if POINTER in p.read_text(encoding="utf-8")}
    assert pointing == set(SECTIONS)


def test_a_dropped_sentence_and_a_copied_example_are_found():
    entries = [("Archiving by moving", "COPY (never move)")]
    good = f"3. COPY\n   (never move) to a safe place.\nMore examples: `{POINTER}`."
    assert problems("r.md", entries, good) == []
    assert problems("r.md", entries, good.replace("never move", "or move"))
    assert problems("r.md", entries, good + "\n- Archiving by\n  moving")
    assert problems("r.md", entries, good.replace(POINTER, "elsewhere"))


def test_a_bullet_without_its_held_by_line_is_refused():
    with pytest.raises(AssertionError, match="no Held by line"):
        parse('# T\n\n## r.md\n\n- one\n- two\n  Held by: "x"\n')
