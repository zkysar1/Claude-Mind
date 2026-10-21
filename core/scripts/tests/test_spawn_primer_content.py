"""Pins the subagent-primer content contract in build-agent-context.py ().

THE GOAL. The subagent primer built by build-agent-context.py (invoked at spawn
time per agent-spawning.md / guard-323) had three gaps, fixed in this change:

  1. GUARDRAILS were kept WHOLE per category — a category like `coordination`
     matched 235 guardrails and every one of them was inlined into the spawned
     prompt. Now the kept set is RELEVANCE-RANKED (retrieval count desc, severity
     tie-break CRITICAL first — the SAME measure the pre-existing fallback path
     already used, now applied to the category-matched set), CAPPED at
     GUARDRAIL_CAP, and the section header reports both the matched total and the
     omitted count. A subagent that was left out of the budget is TOLD so and given
     a search pointer, not silently starved.
  2. LESSONS and KNOWLEDGE could be trimmed to 0 by a tight token budget — zeroing
     the only useful section is the exact defect. Now both hold a BUDGET-RESISTANT
     FLOOR (LESSON_FLOOR / KNOWLEDGE_FLOOR): the trim loops stop at the floor and
     the guardrail trim step (previously ABSENT — prerequisite g-115-11962) absorbs
     the overflow instead.
  3. The primer carried no instruction on how to SEARCH the knowledge base, so a
     subagent could not find what the capped/trimmed primer left out. Now three
     fixed lines are inlined for BOTH roles, naming retrieve.sh --category
     --depth shallow.

THE DEFECT CLASS behind (1)+(3) is guard-1421's: an unannounced omission reads as
a negative conclusion ("no coordination guardrails apply") when in fact 215 were
left out of the budget. The header + NOTE turn that silent gap into a stated,
searchable one.

THIS SUITE DRIVES THE REAL build_context over fixtures rather than testing the
relevance key or the trim loops in isolation, because a test that stubs the walk
leaves the walk untested (guard-1512's corollary, the same reason the confidence
suite below does). The only seam stubbed is the utilization counter read
(`mod._load_all_counters`), pinned to a synthetic map so the retrieval counts are
exact and the test never touches a production store (guard-955). The cap is lowered
via monkeypatch for the cap/omission tests so the mechanism is exercised without
authoring 41 guardrails; the default value is separately pinned.
"""

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest
import yaml

os.environ["STORAGE_BACKEND"] = "local"

_SCRIPTS = Path(__file__).resolve().parents[1]
_TARGET = _SCRIPTS / "build-agent-context.py"


def _load():
    """Import the hyphenated script as a module (no package path exists)."""
    sys.path.insert(0, str(_SCRIPTS))
    spec = importlib.util.spec_from_file_location("_bac_primer_under_test", _TARGET)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Fixture stores
# ---------------------------------------------------------------------------

def _guard(gid, rc, severity, rule):
    return {
        "id": gid,
        "status": "active",
        "category": "testcat",
        "severity": severity,
        "rule": rule,
        # Embedded counters present but UNUSED: the synthetic sidecar (below)
        # wins by the utilization_of sidecar-precedence contract. Kept so a
        # fixture that accidentally relied on embedded counts would still read
        # a plausible value rather than 0.
        "utilization": {"retrieval_count": rc},
    }


# Relevance ordering under the stated measure (retrieval desc, severity tie-break
# CRITICAL<HIGH<MEDIUM<LOW). The expected CONSTRAINTS order is asserted against
# THIS list, so a regression in _relevance_key fails here.
_ORDERED = [
    _guard("g-crit50", 50, "CRITICAL", "rule-crit50"),
    _guard("g-low50", 50, "LOW", "rule-low50"),
    _guard("g-crit30", 30, "CRITICAL", "rule-crit30"),
    _guard("g-crit10", 10, "CRITICAL", "rule-crit10"),
    _guard("g-high10", 10, "HIGH", "rule-high10"),
    _guard("g-low10", 10, "LOW", "rule-low10"),
]
# A non-matching guard that must NOT appear for the `testcat` query.
# Category deliberately DIFFERENT from `testcat` so category_matches() excludes
# it; retrieval 999 proves the exclusion is by CATEGORY, not by relevance rank.
_NOT_MATCHING = dict(_guard("g-other", 999, "CRITICAL", "rule-other"),
                     category="othercat")
GUARDS = _ORDERED + [_NOT_MATCHING]

# Counter map keyed by id — exactly the shape load_all_counters returns.
COUNTERS = {g["id"]: {"retrieval_count": g["utilization"]["retrieval_count"]} for g in GUARDS}

# Five category-matched lessons (MORE than LESSON_FLOOR=3 so the trim loop is
# forced to shed some and we can assert it stops AT the floor, not at 0).
RB = [
    {"id": f"rb-test-{i}", "status": "active", "category": "testcat",
     "title": f"lesson {i}", "content": "x" * 120}
    for i in range(5)
]

# Five category-matched knowledge nodes (keys embed `testcat` so they match).
NODES = {
    f"node-testcat-{i}": {"summary": "summary " + "y" * 100, "confidence": 0.5,
                          "capability_level": "known"}
    for i in range(5)
}


def _write_jsonl(path, records):
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def _write_tree(path, nodes):
    path.write_text(yaml.safe_dump({"nodes": nodes, "entity_index": {}}), encoding="utf-8")


@pytest.fixture
def bac(tmp_path, monkeypatch):
    mod = _load()
    _write_jsonl(tmp_path / "guards.jsonl", GUARDS)
    _write_jsonl(tmp_path / "rb.jsonl", RB)
    _write_tree(tmp_path / "_tree.yaml", NODES)
    monkeypatch.setattr(mod, "GUARD_PATH", tmp_path / "guards.jsonl")
    monkeypatch.setattr(mod, "RB_PATH", tmp_path / "rb.jsonl")
    monkeypatch.setattr(mod, "TREE_PATH", tmp_path / "_tree.yaml")
    monkeypatch.setattr(mod, "WORLD_DIR", tmp_path)
    monkeypatch.setattr(mod, "AGENT_DIR", tmp_path)
    # The ONE stubbed seam: exact, hermetic retrieval counts (guard-955).
    monkeypatch.setattr(mod, "_load_all_counters", lambda world_dir=None: dict(COUNTERS))
    return mod


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _guard_ids(result):
    """Guardrail ids in the order the CONSTRAINTS section rendered them.

    Skips the fixed 'YOU MUST follow these rules:' line (present before the
    first bullet), stops at the first non-bullet line AFTER bullets have
    started (the next section header / blank run)."""
    lines = result.split("\n")
    start = next(i for i, l in enumerate(lines) if "CONSTRAINTS (" in l)
    ids = []
    started = False
    for line in lines[start + 1:]:
        if line.startswith("- "):
            ids.append(line.split("[", 1)[1].split("]", 1)[0])
            started = True
        elif started and line.strip() != "":
            break
    return ids


def _section_count(result, header):
    """The integer in a `── <header> (<n> ...` section header.

    Anchored on '<header> (' (g-115-12591 builder output: the CONSTRAINTS /
    LESSONS / KNOWLEDGE section headers carry '(N ...)', while the
    SEARCHING THE KNOWLEDGE BASE header has no paren) so 'KNOWLEDGE' cannot
    match the search header."""
    marker = header + " ("
    for line in result.split("\n"):
        if marker in line:
            num = line.split("(", 1)[1].split(" ", 1)[0]
            if num.isdigit():
                return int(num)
    return None


def _has_note(result, omitted):
    return f"NOTE: {omitted} more guardrails matched this category" in result


# ---------------------------------------------------------------------------
# (1) Relevance ranking
# ---------------------------------------------------------------------------

def test_relevance_ordering(bac):
    """The kept set is relevance-ordered: retrieval desc, severity tie-break.

    g-crit50 and g-low50 tie on retrieval (50); CRITICAL must rank before LOW.
    g-crit10/g-high10/g-low10 tie on retrieval (10); the order must be
    CRITICAL, HIGH, LOW. A regression in _relevance_key's tie-break or direction
    fails on the exact id sequence.
    """
    result = bac.build_context(["testcat"], "researcher", None, 100_000)
    ids = _guard_ids(result)
    # All six matching guards are under the cap, so all render, in order.
    assert ids == ["g-crit50", "g-low50", "g-crit30", "g-crit10", "g-high10", "g-low10"], ids
    # The non-matching guard must be absent.
    assert "g-other" not in ids


def test_relevance_key_tie_break_is_severity():
    """Isolated key check: equal retrieval -> CRITICAL sorts first (rank 0)."""
    bac = _load()
    c = {"g1": {"retrieval_count": 7}, "g2": {"retrieval_count": 7}}
    assert bac._relevance_key({"id": "g1", "severity": "CRITICAL"}, c) < \
        bac._relevance_key({"id": "g2", "severity": "LOW"}, c)
    # Unknown/absent severity sorts last (rank 4).
    assert bac._relevance_key({"id": "g1", "severity": "CRITICAL"}, c) < \
        bac._relevance_key({"id": "g2"}, c)


# ---------------------------------------------------------------------------
# (1) Cap + omitted-count header + NOTE
# ---------------------------------------------------------------------------

def test_default_cap_is_stated(bac):
    """The cap is a stated constant (verification outcome 1)."""
    assert bac.GUARDRAIL_CAP == 40


def test_cap_omits_least_relevant_with_header_and_note(bac, monkeypatch):
    """Above the cap the least-relevant are dropped; the header counts them; a
    NOTE points the subagent at retrieve.sh for the rest.

    The cap is lowered to 4 (mechanism test, no 41-guard fixture needed); the
    two omitted guards are the two LEAST relevant by the stated measure
    (g-high10, g-low10 at retrieval 10 with the weaker severity tie-break).
    """
    monkeypatch.setattr(bac, "GUARDRAIL_CAP", 4)
    result = bac.build_context(["testcat"], "researcher", None, 100_000)
    ids = _guard_ids(result)
    # Top-4 by relevance kept, in order; the two weakest (retrieval 10, weaker
    # tie-break) omitted.
    assert ids == ["g-crit50", "g-low50", "g-crit30", "g-crit10"], ids
    # Header reports kept of matched + omitted count.
    assert _section_count(result, "CONSTRAINTS") == 4
    assert "4 of 6 matched; 2 omitted, relevance-ranked cap 4" in result
    # NOTE names the omitted count and the search command.
    assert _has_note(result, 2)
    assert "core/scripts/retrieve.sh --category '<free text>' --depth shallow" in result


def test_no_note_when_nothing_omitted(bac):
    """POSITIVE CONTROL: when kept == matched (cap not hit) there is no NOTE —
    an unqualified omission note would read as a false negative (guard-1421)."""
    result = bac.build_context(["testcat"], "researcher", None, 100_000)
    assert not _has_note(result, 0)
    assert "0 omitted" in result


# ---------------------------------------------------------------------------
# (2) Budget-resistant floors + guardrail trim step
# ---------------------------------------------------------------------------

def test_floors_hold_and_guardrails_absorb_overflow(bac):
    """The LOAD-BEARING property: under a tight budget, LESSONS and KNOWLEDGE
    stop at their floors (3) and the guardrail trim step absorbs the overflow.

    Five lessons and five nodes are authored (both ABOVE the floor of 3), and
    max_tokens is tiny enough that the fixed overhead alone exceeds it. Without
    the floors, the pre-fix trim loops would zero both sections; with them, each
    holds 3 and guardrails drop to make room. A regression that trims lessons or
    knowledge past the floor (or deletes the guardrail step) fails.
    """
    result = bac.build_context(["testcat"], "researcher", None, 100)
    # Floors hold: exactly LESSON_FLOOR / KNOWLEDGE_FLOOR survive, not 0, not 5.
    assert _section_count(result, "LESSONS") == bac.LESSON_FLOOR == 3
    assert _section_count(result, "KNOWLEDGE") == bac.KNOWLEDGE_FLOOR == 3
    # Guardrails absorbed the overflow: all six matching guards were shed.
    assert "CONSTRAINTS (0 of 6 matched; 6 omitted" in result
    # NOTE fired via the BUDGET path (kept < matched), not just the cap path.
    assert _has_note(result, 6)


def test_guardrail_trim_rebuilds_header_each_pop(bac, monkeypatch):
    """WIRING: the guardrail trim loop re-renders the CONSTRAINTS header via
    _rebuild_constraints_section on every pop, so the omitted count in the FINAL
    output reflects the post-trim keep count, not the pre-trim one.

    A stale-header regression (the NOTE-refresh bug class) would leave the header
    claiming the cap keep count even though the budget trimmed fewer.
    """
    monkeypatch.setattr(bac, "GUARDRAIL_CAP", 40)
    result = bac.build_context(["testcat"], "researcher", None, 100)
    # After budget trim, zero guards remain; the header must say 0 kept / 6 omitted.
    assert "CONSTRAINTS (0 of 6 matched; 6 omitted, relevance-ranked cap 40)" in result


def test_floors_respected_even_when_category_has_nothing(bac):
    """A category whose stores hold no matching entries does not gain a
    SYNTHETIC floor — the floor is a floor on MATCHED entries.

    Uses a fresh query that matches none of the fixtures. NOTE: the builder's
    PRE-EXISTING top-3-most-retrieved fallback fills LESSONS when a category
    matches nothing (that behaviour predates this goal and is unchanged), so
    LESSONS renders 3 via the fallback — the point is that those are real
    fallback entries, not fabricated floor entries, and KNOWLEDGE (which has no
    fallback path) renders exactly 0.
    """
    result = bac.build_context(["zzz-nomatch"], "researcher", None, 100)
    # Knowledge has no fallback: an empty match renders 0, floor aside.
    assert "KNOWLEDGE (0 nodes)" in result
    # Lessons are filled by the existing fallback (3 real entries), and the trim
    # loop holds them AT the floor of 3 rather than zeroing them under budget.
    assert _section_count(result, "LESSONS") == bac.LESSON_FLOOR == 3


# ---------------------------------------------------------------------------
# (3) Three fixed KB-search lines, both roles
# ---------------------------------------------------------------------------

def test_search_lines_present_for_both_roles(bac):
    """The three fixed knowledge-base search lines are inlined for BOTH roles
    (verification outcome 3). Each line is asserted on a distinctive stable
    substring so a reword that keeps the instruction still passes, but a DELETED
    line fails.
    """
    for role in ("researcher", "executor"):
        result = bac.build_context(["testcat"], role, None, 100_000)
        assert "SEARCHING THE KNOWLEDGE BASE" in result
        # Line 1: name the search command + depth.
        assert 'retrieve.sh --category "<free text>" --depth shallow' in result
        # Line 2: read the returned rows first.
        assert "Read the returned reasoning-bank and guardrail rows FIRST" in result
        # Line 3: empty result is not a negative conclusion.
        assert "A search that returns nothing is NOT a negative conclusion" in result


def test_search_lines_are_fixed_across_budgets(bac):
    """The search lines survive budget trim — they are identity-level context,
    never cut (they sit above the token-enforcement block)."""
    result = bac.build_context(["testcat"], "researcher", None, 100)
    assert 'retrieve.sh --category "<free text>" --depth shallow' in result
    assert "A search that returns nothing is NOT a negative conclusion" in result


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
