"""test_target_state_scan_prefilter.py —  regression test (add-goal latency).

THE COST. The duplication gate's target_state check runs `_infer_targets_from_identifiers`
on every add-goal whose text names two or more class-shaped identifiers but no file path.
Its inner walk, `_scan_root_for_co_occurrence`, searched EVERY file once per identifier with
a compiled `\\bIDENT\\b`. Measured offline on a stored 2,170-character goal body (one warm
call of the gate phase, cProfile): 21,776 `re.Pattern.search` calls = 1.61 s of a 3.7 s
call. The live timing line shows `gate=` as the largest phase of 21 of 22 filings.

THE FIX. A whole-word hit needs the identifier as a SUBSTRING, so `ident in content` (a
C-level scan) now runs first, and the regex stays the arbiter of word boundaries. The result
set must not change; only the number of regex calls does.

MEASURED, not assumed (a differential of the pre-change code from `git show HEAD:` against
the working tree, both loaded as modules, same roots, same identifiers): 27 cases (13 stored
goal bodies plus 14 identifier sets drawn from real files so that hits exist), 0 unequal,
17 with at least one hit. Total 33.20 s before, 3.13 s after. Per case: 5.18 s -> 0.28 s,
2.05 s -> 0.14 s. The remaining time is the walk and the file reads.

WHAT EACH TEST PINS (guard-4637). Mutation proofs, measured with
core/scripts/mutation-proof-test.sh against `_scan_root_for_co_occurrence` (M3 on an isolated
copy, so the production file was never sabotaged), and the tests each one reddens:

  M1  drop the substring prefilter (regex only, the pre-change shape)   -> test 1 only
  M2  replace the word-boundary regex with the bare substring test      -> tests 1, 2, 4
  M3  drop the self-reference exclusion (`i != file_stem`)              -> tests 3, 4

Every test is red under at least one mutation. Test 1 is the only test M1 reddens, so it is the
one that pins the speed; M2 reddens it as well (the regex never runs), so "red under its own
mutation and under no other" would be false of it and is not claimed.

  1. test_regex_runs_only_on_files_that_hold_the_identifier_text
       the SPEED guarantee: the regex call counts equal the number of (file, identifier)
       pairs whose text is present. Result-only checks stay green when the prefilter is
       reverted, so this one counts calls.
  2. test_a_substring_that_is_not_a_whole_word_is_not_a_hit (and its underscore twin)
       the SEMANTICS guarantee: `AlphaWidget` inside `AlphaWidgetExtra` passes the
       substring test and must still be refused by the word-boundary regex (guard-3805: a
       bare containment test matches the shorter name inside the longer one; guard-1679:
       `_` and digits are word characters). A prefilter that REPLACED the regex goes red.
  3. test_a_class_file_is_not_a_hit_for_its_own_name
       the self-reference exclusion (`i != file_stem`) survived the rewrite.
  4. test_matches_the_regex_only_expression_on_a_random_corpus
       a differential against the pre-change expression over a seeded corpus that mixes
       whole-word uses, near-misses, plain words and class-named files; asserts the corpus
       holds both hits and near-misses so the comparison cannot be vacuous.

The production function is called in every test (guard-4323: validate a rewrite through the
production predicate, not an equivalent written in the probe). The reference expression in
test 4 only produces the EXPECTED values.

Cross-refs: g-115-6676 (this change), rb-100278 (find a literal the match must contain and
run the regex only where it exists), guard-3805, guard-1679, guard-4323, guard-4637,
test_target_state_citation_inference_branch.py (the same module, the same walk).
"""
from __future__ import annotations

import importlib.util
import random
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

# Same lazy import pattern as test_target_state_citation_inference_branch.py.
TS_PATH = CORE_SCRIPTS / "_target_state.py"
spec = importlib.util.spec_from_file_location("_target_state", TS_PATH)
ts_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ts_mod)

scan = ts_mod._scan_root_for_co_occurrence
MAX_BYTES = 256 * 1024


class _Spy:
    """Stands in for a compiled `\\bIDENT\\b`: the same .search, plus a call count."""

    def __init__(self, ident: str):
        self.pat = re.compile(r"\b" + re.escape(ident) + r"\b")
        self.calls = 0

    def search(self, text: str):
        self.calls += 1
        return self.pat.search(text)


def _spies(*idents: str) -> dict:
    return {i: _Spy(i) for i in idents}


def _write(root: Path, name: str, text: str) -> str:
    p = root / name
    p.write_text(text, encoding="utf-8")
    return str(p)


def test_regex_runs_only_on_files_that_hold_the_identifier_text(tmp_path):
    both = _write(tmp_path, "both.py", "AlphaWidget talks to BetaWidget\n")
    _write(tmp_path, "one.py", "only AlphaWidget is named here\n")
    _write(tmp_path, "none.py", "nothing relevant is named in this file at all\n")
    spies = _spies("AlphaWidget", "BetaWidget")

    out = scan(tmp_path, spies, 100, MAX_BYTES)

    assert out == [(both, 2)]
    # Three files x two identifiers = six pairs. Only three pairs hold the text, so the
    # regex may run three times: AlphaWidget in both.py and one.py, BetaWidget in both.py.
    assert spies["AlphaWidget"].calls == 2
    assert spies["BetaWidget"].calls == 1


def test_a_substring_that_is_not_a_whole_word_is_not_a_hit(tmp_path):
    # `AlphaWidget` is INSIDE `AlphaWidgetExtra`: the substring test passes, the regex must refuse.
    _write(tmp_path, "inside.py", "AlphaWidgetExtra and BetaWidget\n")
    # `_` and digits are word characters, so no boundary follows these either (guard-1679).
    _write(tmp_path, "glued.py", "AlphaWidget_v2 and BetaWidget2\n")
    whole = _write(tmp_path, "whole.py", "AlphaWidget and BetaWidget\n")

    out = scan(tmp_path, _spies("AlphaWidget", "BetaWidget"), 100, MAX_BYTES)

    assert [p for p, _ in out] == [whole]


def test_a_class_file_is_not_a_hit_for_its_own_name(tmp_path):
    own = _write(tmp_path, "AlphaWidget.py", "class AlphaWidget uses BetaWidget and GammaWidget\n")
    # BetaWidget.py names AlphaWidget and itself; its own name is excluded, leaving one hit: not enough.
    _write(tmp_path, "BetaWidget.py", "AlphaWidget mentions BetaWidget\n")

    out = scan(tmp_path, _spies("AlphaWidget", "BetaWidget", "GammaWidget"), 100, MAX_BYTES)

    assert out == [(own, 2)]


def test_matches_the_regex_only_expression_on_a_random_corpus(tmp_path):
    idents = ["AlphaWidget", "BetaWidget", "GammaWidget", "DeltaWidget", "EpsilonWidget"]
    near_misses = ["AlphaWidgetExtra", "xAlphaWidget", "AlphaWidget_v2", "AlphaWidget2",
                   "alphawidget", "BetaWidgetry", "GammaWidget9", "pre_DeltaWidget"]
    words = ["the", "drain", "cycle", "returns", "value", "self", "import", "def", "x", "42"]
    rng = random.Random(6676)

    expected = []
    n_files = 90
    for n in range(n_files):
        stem = rng.choice(idents) if n % 9 == 0 else "mod%03d" % n
        tokens = [rng.choice(words) for _ in range(rng.randint(3, 12))]
        tokens += rng.sample(idents, rng.randint(0, 4))
        tokens += rng.sample(near_misses, rng.randint(0, 3))
        rng.shuffle(tokens)
        text = " ".join(tokens) + "\n"
        path = _write(tmp_path, stem + ".py" if not (tmp_path / (stem + ".py")).exists() else "dup%03d.py" % n, text)
        file_stem = Path(path).stem
        # The PRE-CHANGE expression, regex only: the oracle for what the scan must return.
        hits = {i for i in idents if i != file_stem and re.search(r"\b" + re.escape(i) + r"\b", text)}
        if len(hits) >= ts_mod._INFER_MIN_IDENTIFIERS:
            expected.append((path, len(hits)))

    # The corpus must hold both outcomes, or the comparison below proves nothing.
    assert 0 < len(expected) < n_files

    got = scan(tmp_path, _spies(*idents), 1000, MAX_BYTES)

    assert sorted(got) == sorted(expected)
