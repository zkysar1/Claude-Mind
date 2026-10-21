"""Ratchet: no credential-bearing argument on a command line anywhere in the framework tree ().

WHY THIS FILE EXISTS. Fixing the credential-in-argv sites one by one leaves the exposure where it was the day a new
call site, or a copyable example in a document, brings it back: the old census was a grep run once, by hand. This test
re-derives the population from the tree on every run. A command-line argument is readable by every local user from
/proc/<pid>/cmdline for the life of the call, so a credential belongs in a curl config on stdin or on a private
descriptor, never in an argument. core/config/conventions/secrets.md carries the rule; core/scripts/
credential_argv_census.py carries the patterns and says what it does and does not read.

TWO LAYERS, because one alone is not a census (rb-6464):
  residue    every counted line is either excused by an allowlist entry or reported by name;
  integrity  every entry matches EXACTLY ONE counted line. Zero means the source was reworded and the entry excuses
             nothing while still looking like coverage; two or more means it is absorbing new lines.
The allowlist only shrinks. Delete an entry in the same change that removes its line.

THE PREDICATE IS PINNED. A zero from the ratchet means nothing unless the patterns see the dangerous shapes and ignore
the ordinary ones, so every pattern has a positive control that must fire and a set of known negatives (the fixed
shapes, and the shell tests and greps that share a flag) that must stay quiet. The scan also has to prove it saw the
tree: a root with no files is a scan that looked at nothing.

This file covers the framework roots. The domain trees (world scripts, conventions, knowledge, skills) are covered by
the same engine in the domain suite, which owns its own allowlist.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR.parent))

import credential_argv_census as cac  # noqa: E402

REPO = SCRIPT_DIR.parents[2]

ROOTS = [
    ("core/scripts", REPO / "core" / "scripts", True),
    ("mind_api/src", REPO / "mind_api" / "src", True),
    ("core/config", REPO / "core" / "config", False),
    (".claude/rules", REPO / ".claude" / "rules", False),
]

ALLOW = [
    cac.Allow(
        "core/scripts", "_runtime.sh", 'curl -H "Authorization: Bearer ${_rt_b}" "$@"',
        "Windows-class OSTYPE residual: a native curl may not be able to open /dev/fd/N, and that cannot be tested on "
        "the boxes that build this. Pinned by test_windows_class_ostype_keeps_the_header_argument in "
        "test_core_scripts_token_not_in_curl_argv.py. Lifting it is a decision: change that test and delete this entry."),
]

REMEDY = ("Hand the credential to curl as a config instead of an argument: `curl ... -K - <<CFG` with a header line in "
          "the here-doc (stdin free), or `-K /dev/fd/3` fed by a here-string (stdin carrying a request body). A "
          "bash-builtin printf piped to `curl -K -` is also clean; /usr/bin/printf and `env printf` are not. If the "
          "line is a false positive or a documented residual, add an Allow entry with the reason - never reword the "
          "documentation to get past the scan (guard-7000).")


@pytest.fixture(scope="module")
def tree():
    hits, stats = cac.scan(ROOTS)
    return hits, stats, cac.reconcile(hits, ALLOW)


# ---- the predicate has teeth -------------------------------------------------------------------------------------

def test_every_pattern_has_a_control():
    assert set(cac.CONTROLS) == set(cac.PATTERNS), "a pattern without a control is a pattern nobody has seen fire"


@pytest.mark.parametrize("pattern,line", [(k, l) for k, ls in cac.CONTROLS.items() for l in ls])
def test_each_control_line_fires_its_pattern(pattern, line):
    assert pattern in cac.matching_patterns(line), line


@pytest.mark.parametrize("line", cac.DEFUSED)
def test_known_negative_shapes_match_nothing(line):
    assert cac.matching_patterns(line) == [], line


def test_the_scan_flags_an_injected_site_skips_comments_and_tests_dirs(tmp_path):
    bad = cac.CONTROLS["G0"][0]
    (tmp_path / "wrapper.sh").write_text("#!/bin/bash\n" + bad + "\n")
    (tmp_path / "note.sh").write_text("# " + bad + "\n")
    (tmp_path / "example.md").write_text("```\n" + bad + "\n```\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "fixture.sh").write_text(bad + "\n")
    hits, stats = cac.scan([("tmp", tmp_path, True)])
    unlisted, stale, ambiguous = cac.reconcile(hits, [])
    assert sorted((h.rel, h.kind) for h in unlisted) == [("example.md", "doc"), ("wrapper.sh", "code")]
    assert stale == [] and ambiguous == []
    assert stats["tmp"]["files"] == 3, "the tests directory must not be scanned when skip_tests is set"


# ---- the allowlist is an exact-key contract ----------------------------------------------------------------------

def _hit(text, kind="code", lineno=1, rel="a.sh", pattern="G0"):
    return cac.Hit("r", rel, lineno, pattern, kind, text)


def test_an_exact_entry_excuses_its_line():
    unlisted, stale, ambiguous = cac.reconcile([_hit("x")], [cac.Allow("r", "a.sh", "x", "why")])
    assert (unlisted, stale, ambiguous) == ([], [], [])


def test_an_entry_that_matches_nothing_is_stale_unless_in_flight():
    unlisted, stale, _ = cac.reconcile([], [cac.Allow("r", "a.sh", "x", "why")])
    assert [a.text for a in stale] == ["x"]
    unlisted, stale, _ = cac.reconcile([], [cac.Allow("r", "a.sh", "x", "why", in_flight=True)])
    assert stale == []


def test_an_entry_that_matches_two_lines_is_ambiguous():
    unlisted, stale, ambiguous = cac.reconcile([_hit("x", lineno=1), _hit("x", lineno=2)], [cac.Allow("r", "a.sh", "x", "why")])
    assert len(ambiguous) == 1 and unlisted == []


def test_a_comment_line_cannot_satisfy_an_entry():
    unlisted, stale, _ = cac.reconcile([_hit("x", kind="comment")], [cac.Allow("r", "a.sh", "x", "why")])
    assert [a.text for a in stale] == ["x"] and unlisted == []


def test_an_entry_does_not_excuse_the_same_text_in_another_file():
    unlisted, stale, _ = cac.reconcile([_hit("x", rel="b.sh")], [cac.Allow("r", "a.sh", "x", "why")])
    assert [h.rel for h in unlisted] == ["b.sh"] and len(stale) == 1


def test_one_line_matching_two_patterns_is_reported_once():
    unlisted, _, _ = cac.reconcile([_hit("x", pattern="G0"), _hit("x", pattern="G1")], [])
    assert len(unlisted) == 1


# ---- the tree --------------------------------------------------------------------------------------------------

def test_the_scan_saw_every_root(tree):
    _, stats, _ = tree
    empty = {label: s for label, s in stats.items() if s["files"] == 0 or s["bytes"] == 0}
    assert not empty, "a root with no files is a scan that looked at nothing: %s" % empty


def test_the_framework_tree_has_no_unlisted_credential_argument(tree):
    _, _, (unlisted, _, _) = tree
    assert not unlisted, "credential-bearing argument(s) on a command line:\n%s\n%s" % (cac.describe(unlisted), REMEDY)


def test_every_allowlist_entry_matches_exactly_one_live_line(tree):
    _, _, (_, stale, ambiguous) = tree
    assert not stale, "stale allowlist entries (the line is gone - delete the entry):\n%s" % "\n".join(
        "  %s:%s %s" % (a.label, a.rel, cac.redact(a.text)) for a in stale)
    assert not ambiguous, "allowlist entries matching more than one line: %s" % [
        (a.rel, cac.redact(a.text), keys) for a, keys in ambiguous]


def test_every_allowlist_entry_states_a_reason():
    assert all(len(a.reason) >= 40 for a in ALLOW), "an exemption without a reason is a hole with a label"
