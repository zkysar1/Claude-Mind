"""Tests that the commons lane's written contract still says what its code does ().

The lane grew a third source (pattern signatures) after its wrapper header and its convention had
been written for two. Nothing failed: both kept listing `reasoning-bank|guardrail|all`, and a reader
who trusted the usage line would never have known `--source pattern-signature` exists. The
convention also carried a second copy of its trigger and sources sections, the older copy still
telling an operator to arm a world by hand-editing the file that `arm` now writes. These tests pin
the parts of that contract a machine can compare, so the next source or the next merge cannot leave
them behind:

  - the `--source` list in the wrapper header and in the convention is the list the code accepts;
  - the convention's sources table has a row for each source with the reader script the code runs;
  - the convention names every reader script in the paragraph that says how a store is read;
  - the convention holds each heading once.

Every check has a positive control beside it: the same helper is shown to see a fault in a text that
has one. Every string here is invented or read from the files under test.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_commons_lane_docs.py -q
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import commons_lane as lane  # noqa: E402

DOC = SCRIPTS.parent / "config" / "conventions" / "commons-contribution.md"
WRAPPER = SCRIPTS / "commons-lane.sh"
USAGE = re.compile(r"commons-lane\.sh queue \[--dry-run\] \[--since DATE\] \[--source ([A-Za-z|-]+)\] \[--json\]")
READ_PARAGRAPH = "The lane reads each store through its reader script"


def usage_choices(text: str) -> list:
    """The `--source` choices of the one `queue` usage line in `text`."""
    found = USAGE.findall(text)
    assert len(found) == 1, f"expected one queue usage line with a --source list, found {len(found)}"
    return found[0].split("|")


def headings(text: str) -> list:
    """Markdown headings outside fenced blocks, in order."""
    out, fenced = [], False
    for line in text.split("\n"):
        if line.startswith("```"):
            fenced = not fenced
        elif not fenced and line.startswith("#"):
            out.append(line.strip())
    return out


def repeated(items: list) -> list:
    return sorted({x for x in items if items.count(x) > 1})


def accepted() -> list:
    return sorted(lane.SOURCES + ("all",))


def test_the_wrapper_header_lists_every_source_the_code_accepts():
    assert sorted(usage_choices(WRAPPER.read_text(encoding="utf-8"))) == accepted()


def test_the_convention_usage_line_lists_every_source_the_code_accepts():
    assert sorted(usage_choices(DOC.read_text(encoding="utf-8"))) == accepted()


def test_the_usage_check_sees_a_missing_and_a_surplus_source():
    line = "commons-lane.sh queue [--dry-run] [--since DATE] [--source {}] [--json]"
    assert usage_choices(line.format("reasoning-bank|guardrail|all")) != accepted()
    assert sorted(usage_choices(line.format("|".join(lane.SOURCES + ("all", "journal"))))) != accepted()
    assert sorted(usage_choices(line.format("|".join(lane.SOURCES + ("all",))))) == accepted()


def test_the_convention_has_a_sources_row_for_each_source_with_the_reader_the_code_runs():
    text = DOC.read_text(encoding="utf-8")
    assert set(lane.READERS) == set(lane.SOURCES)
    for source in lane.SOURCES:
        assert f"| `{source}` | `{lane.READERS[source]}` |" in text, f"no sources row for {source}"


def test_the_convention_names_every_reader_in_the_paragraph_that_says_how_a_store_is_read():
    text = DOC.read_text(encoding="utf-8")
    start = text.index(READ_PARAGRAPH)
    end = text.find("\n\n", start)
    paragraph = " ".join(text[start:end if end != -1 else len(text)].split())
    for source in lane.SOURCES:
        assert f"`{lane.READERS[source]} --active`" in paragraph, f"reader of {source} missing from the paragraph"


def test_the_convention_holds_each_heading_once():
    assert repeated(headings(DOC.read_text(encoding="utf-8"))) == []


def test_the_heading_check_sees_a_repeated_heading_and_skips_a_fenced_one():
    assert repeated(headings("# A\n\n## B\n\n## B\n")) == ["## B"]
    assert repeated(headings("# A\n\n## B\n\n```\n## B\n```\n")) == []
