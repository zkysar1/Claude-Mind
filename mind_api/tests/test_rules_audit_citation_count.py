""": the rules-audit citation count must equal the two-regex findall it replaced.

The audit used to run `prefixed.findall(haystack) + bare.findall(haystack)` per rule over a
haystack of every journal, experience trace and convention; the lookbehind patterns cost
about 1.8 s per call on an agent with real data (148 calls, 262 s). `_count_rule_citations`
reaches the same count from str.find hits plus an anchored match(). It exists twice (the
CLI and the daemon handler, kept as verbatim copies), so both are pinned here against the
original patterns on a haystack built to hit every lookbehind, boundary and overlap edge.
"""
import importlib.util
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_cli():
    spec = importlib.util.spec_from_file_location(
        "utilization_stats_cli", REPO_ROOT / "core" / "scripts" / "utilization-stats.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _daemon():
    from mind_api.src.endpoints import utilization
    return utilization


def _reference_count(haystack, stem):
    """The pre- implementation, verbatim."""
    prefixed_pat = re.compile(rf"\.claude/rules/{re.escape(stem)}(?:\.md)?\b")
    bare_pat = re.compile(rf"(?<![\w-])(?<!\.claude/rules/){re.escape(stem)}\.md\b")
    return len(prefixed_pat.findall(haystack)) + len(bare_pat.findall(haystack))


STEM = "read-before-edit"
HAYSTACKS = {
    "prefixed with md": f"see .claude/rules/{STEM}.md for details",
    "prefixed without md": f"see .claude/rules/{STEM} for details",
    "bare": f"the rule {STEM}.md says",
    "prefixed is not also counted as bare": f".claude/rules/{STEM}.md and {STEM}.md",
    "hyphen before the stem is not a bare cite": f"test-{STEM}.md",
    "word char before the stem is not a bare cite": f"x{STEM}.md",
    "longer name after the stem is not a cite": f"{STEM}-extra.md and .claude/rules/{STEM}-extra.md",
    "stem at the very start": f"{STEM}.md opens the text",
    "stem inside the first 14 chars": f"a {STEM}.md",
    "back to back": f"{STEM}.md{STEM}.md {STEM}.md\n{STEM}.md",
    "prefixed twice": f".claude/rules/{STEM}.md .claude/rules/{STEM}",
    "no hit": "nothing here at all",
    "empty": "",
    "stem without md": f"just {STEM} alone",
}


@pytest.mark.parametrize("name", sorted(HAYSTACKS))
def test_cli_count_matches_the_replaced_regex_pair(name):
    cli = _load_cli()
    assert cli._count_rule_citations(HAYSTACKS[name], STEM) == _reference_count(HAYSTACKS[name], STEM)


@pytest.mark.parametrize("name", sorted(HAYSTACKS))
def test_daemon_count_matches_the_replaced_regex_pair(name):
    assert _daemon()._count_rule_citations(HAYSTACKS[name], STEM) == _reference_count(HAYSTACKS[name], STEM)


def test_self_overlapping_stem_counts_like_findall():
    """A stem that can overlap itself is where hand-rolled find loops drift from findall."""
    stem = "aa"
    hay = "aa.md aa.mdaa.md .claude/rules/aa.md .claude/rules/aaa.md"
    assert _daemon()._count_rule_citations(hay, stem) == _reference_count(hay, stem)
    assert _load_cli()._count_rule_citations(hay, stem) == _reference_count(hay, stem)


def test_stems_that_overlap_the_matched_text_count_like_findall():
    """Found by fuzzing the helper against the original pair: a stem such as `md` recurs INSIDE
    the `.md` of a match, and without the b_end non-overlap guard the helper counts 3
    where findall counts 2 on this text."""
    stem, hay = "md", "a -.claude/rules/rules.md.md.md.md"
    assert _reference_count(hay, stem) == 2
    assert _load_cli()._count_rule_citations(hay, stem) == 2
    assert _daemon()._count_rule_citations(hay, stem) == 2


def test_the_haystack_cases_are_not_all_zero():
    """Positive control: at least the cases that should hit do, so equal-to-reference is not 0 == 0."""
    # "x.mdx.md": the first has no word boundary after .md and the second follows a word char,
    # so only the space-separated and the newline-separated cites count
    assert _reference_count(HAYSTACKS["back to back"], STEM) == 2
    assert _reference_count(HAYSTACKS["prefixed twice"], STEM) == 2
    assert _reference_count(HAYSTACKS["hyphen before the stem is not a bare cite"], STEM) == 0
