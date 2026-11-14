"""Tests for commons_screen_fuzz.py, the differential fuzz of the screen port (, unit U2C).

The fuzz itself needs node and the gateway's compiled dist (COMMONS_GATEWAY_DIST); these tests need neither,
except the last, which skips without them. They keep the TOOL honest, because a fuzz that stops reaching a
detector, or a sabotage that stops changing anything, still reports "0 differences".

WHAT EACH TEST GUARDS
  determinism     a seed makes the same patterns, so a reported difference can be reproduced
  reach           the generator reaches every reason family and every residual-table entry of the port: an
                  entry added to the table with no template that fires it turns this red
  comparison      pass, the reasons, their order and their number are all compared
  sabotages       each named sabotage changes the port's answer on a pattern built for it, and undoing it
                  restores the answer, so "the comparison saw the fault" means something
  end to end      against the real gate: no difference on the port, and a seen difference on a sabotaged port
"""

from __future__ import annotations

import os
import shutil
import sys
from collections import Counter
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import commons_screen as screen  # noqa: E402
import commons_screen_fuzz as fuzz  # noqa: E402

POOL = list(fuzz.PUNCT) + fuzz.EXOTIC_WS     # no node here to vote on the rest of the candidates


def _patterns(seed, n):
    gen = fuzz.Gen(seed, POOL)
    return [gen.pattern() for _ in range(n)]


def test_a_seed_makes_the_same_patterns_and_another_seed_does_not():
    assert _patterns(7, 200) == _patterns(7, 200)
    assert _patterns(7, 200) != _patterns(8, 200)


def test_the_generator_reaches_every_reason_family_and_every_table_entry():
    patterns = _patterns(3, 6000)
    families, reach = Counter(), Counter()
    for p in patterns:
        for reason in screen.leakage_test(p)[1]:
            families[fuzz.family_of(reason)] += 1
        units = screen._units(screen.leakage_text(p))
        for i, (_, pattern) in enumerate(screen.RESIDUAL_PATTERNS):
            if pattern.search(units):
                reach[i] += 1
    wanted = {kind for kind, _ in screen.RESIDUAL_PATTERNS} | {"SECRET"}
    thin = {k: families[k] for k in wanted if families[k] < fuzz.MIN_PER_FAMILY}
    assert not thin, f"families the generator barely reaches: {thin}"
    cold = [i for i in range(len(screen.RESIDUAL_PATTERNS)) if reach[i] < 10]
    assert not cold, f"table entries (by index) the generator barely reaches: {cold}; add a template that fires them"


def test_the_comparison_sees_pass_reasons_their_order_and_their_number():
    patterns = _patterns(5, 300)
    gate = [[ok, list(reasons)] for ok, reasons in map(screen.leakage_test, patterns)]
    assert fuzz.differences(patterns, gate) == [], "the port must agree with answers it produced itself"
    several = next(i for i, g in enumerate(gate) if len(set(g[1])) >= 2)
    flagged = next(i for i, g in enumerate(gate) if g[1])

    def only(changed, index):
        return [d[0] for d in fuzz.differences(patterns, changed)] == [index]

    flipped = [list(g) for g in gate]
    flipped[flagged][0] = not flipped[flagged][0]
    assert only(flipped, flagged)
    reordered = [list(g) for g in gate]
    reordered[several] = [gate[several][0], list(reversed(gate[several][1]))]
    assert only(reordered, several)
    longer = [list(g) for g in gate]
    longer[flagged] = [gate[flagged][0], gate[flagged][1] + ["Residual EMAIL detected: [EMAIL:len=3]"]]
    assert only(longer, flagged)
    shorter = [list(g) for g in gate]
    shorter[flagged] = [gate[flagged][0], gate[flagged][1][:-1]]
    assert only(shorter, flagged)


# One pattern per sabotage, built so the sabotaged port answers differently from the real one.
SABOTAGE_TEXTS = {
    "drop-entry:0": "write to bob.smith@example.org today",
    "drop-entry:29": "see acme.tech today",
    "drop-entry:30": "at srv01 today",
    "drop-entry:31": "name: Jane Public ok",
    "drop-entry:32": "username: jdoe42 ok",
    "luhn-always": "card 4111 1111 1111 1112 on file",
    "utf16-off": "DOB:" + "\U0001f600" * 8 + " 1990-04-12 ok",
    "hostname-boundary": "call model.to(device) now",
    "entropy-plus": "tok s1iE6essliornl1ol6o0xxrn ok",          # Shannon entropy 3.4906: under the bar of 3.5 by less than 0.02
}


def _text_pattern(text):
    return {"context": text, "approach": [], "outcome": "", "lesson": "", "tags": [], "signature": "", "sourceTraceIds": []}


def test_every_sabotage_has_a_pattern_built_for_it():
    assert set(SABOTAGE_TEXTS) == set(fuzz.SABOTAGES)


@pytest.mark.parametrize("name", fuzz.SABOTAGES)
def test_a_sabotage_changes_the_answer_and_undoing_it_restores_the_answer(name):
    pattern = _text_pattern(SABOTAGE_TEXTS[name])
    real = screen.leakage_test(pattern)
    undo = fuzz.sabotage(name)
    try:
        sabotaged = screen.leakage_test(pattern)
    finally:
        undo()
    assert sabotaged != real, f"{name} no longer changes anything it was built to change"
    assert screen.leakage_test(pattern) == real, f"undoing {name} did not restore the port"


@pytest.mark.skipif(not shutil.which("node") or not os.environ.get("COMMONS_GATEWAY_DIST"),
                    reason="needs node and COMMONS_GATEWAY_DIST (the gateway's compiled dist/engine directory)")
def test_against_the_real_gate_the_port_agrees_and_a_sabotaged_port_does_not(tmp_path):
    dist = os.environ["COMMONS_GATEWAY_DIST"]
    common = ["--dist", dist, "--work-dir", str(tmp_path), "--count", "3000", "--batch", "3000"]
    assert fuzz.main(common + ["--reach-sample", "0"]) == 0
    assert fuzz.main(common + ["--sabotage", "drop-entry:29", "--sabotage-count", "3000"]) == 0
