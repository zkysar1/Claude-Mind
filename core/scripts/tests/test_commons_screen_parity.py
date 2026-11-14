"""Parity of commons_screen.py with the commons gateway's compiled privacy gate (, unit U2b).

fixtures/commons-screen-goldens.json records what the gateway's REAL gate answers over a designed
corpus, and test_commons_screen_goldens.py proves the file a sound yardstick. This file measures the
Python port against it. It needs no node and no gateway checkout.

WHAT EACH TEST GUARDS
  corpus         the cases the other tests compare are the whole recorded corpus, in both classes, so
                 none of them can pass by comparing nothing (an emptied or cut corpus turns this red)
  table          the port embeds the gateway's residual table verbatim: kind, regex source and flags,
                 in the gateway's order, so a re-port is a change to those strings and nothing else
  verdicts       every case gets the gateway's (pass, reasons), compared exactly and in order; a
                 mismatch is told apart as a matching drift or a text-assembly drift by the recorded
                 hash of the text the gateway scanned
  text assembly  leakage_text reproduces every recorded text hash
  source tie     SCREEN_SOURCE names the tag and commit the goldens were generated from and the port
                 declares itself complete, so a regenerated corpus cannot sit beside a stale port
  speed          the corpus's long-run cases finish inside a bound a runaway pattern would break

Teeth: a table of 63 single-site sabotages of the port and of the lane's wiring (29 entries then) is red
under this file or test_commons_screen.py. A table of 104 for the four entries added at v1.0.10 is red
under this file, test_commons_screen.py and test_commons_screen_goldens.py taken together
(core/config/rationale/commons-contribution-lane.md, "How the port is held to the gateway"); 33 of the 104
are red only through the table-verbatim test below, not through any recorded case.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
from functools import lru_cache
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import commons_screen as screen  # noqa: E402

GOLDENS = Path(__file__).resolve().parent / "fixtures" / "commons-screen-goldens.json"
SHOWN = 5          # how many disagreeing cases a failure message spells out
PERF_BOUND_S = 5.0  # the long-run cases take milliseconds; a pattern gone quadratic does not


@lru_cache(maxsize=1)
def _goldens():
    return json.loads(GOLDENS.read_text(encoding="utf-8"))


def _text_sha256(text):
    # a lone surrogate becomes U+FFFD, as it does when the gate's text is hashed as UTF-8
    return hashlib.sha256(text.encode("utf-16", "surrogatepass").decode("utf-16", "replace").encode("utf-8")).hexdigest()


def test_the_cases_compared_are_the_whole_recorded_corpus():
    # name the operands: a parity test that compares an empty or a cut corpus passes
    goldens = _goldens()
    cases, counts = goldens["cases"], goldens["_meta"]["counts"]
    passing = sum(1 for c in cases if c["expect"]["pass"])
    assert (len(cases), passing, len(cases) - passing) == (counts["cases"], counts["pass"], counts["flagged"])
    assert passing >= 100 and len(cases) - passing >= 250, "too thin to tell a port that never flags from the gateway"


def test_the_port_embeds_the_gateways_residual_table_verbatim():
    gateway = [(e["kind"], e["source"], e["flags"]) for e in _goldens()["_meta"]["residual_table"]]
    assert screen.RESIDUAL_SOURCES == gateway
    assert [kind for kind, _ in screen.RESIDUAL_PATTERNS] == [kind for kind, _, _ in gateway]


def test_every_case_gets_the_gateways_verdict():
    cases = _goldens()["cases"]
    wrong = []
    for c in cases:
        want = c["expect"]
        got = screen.leakage_test(c["pattern"])
        if got != (want["pass"], want["reasons"]):
            same_text = _text_sha256(screen.leakage_text(c["pattern"])) == want["text_sha256"]
            wrong.append(f"{c['id']} [{'matching' if same_text else 'text assembly'}]\n"
                         f"    port:    {got[1]}\n    gateway: {want['reasons']}")
    assert not wrong, (f"{len(wrong)} of {len(cases)} cases differ from the gateway; first {SHOWN}:\n"
                       + "\n".join(wrong[:SHOWN]))


def test_text_assembly_reproduces_every_recorded_text_hash():
    wrong = [c["id"] for c in _goldens()["cases"]
             if _text_sha256(screen.leakage_text(c["pattern"])) != c["expect"]["text_sha256"]]
    assert not wrong, f"{len(wrong)} case(s) assemble to a different text than the gateway scanned: {wrong[:10]}"


def test_the_port_names_the_gateway_it_was_measured_against_and_declares_itself_complete():
    ref = _goldens()["_meta"]["source"]["ref"]
    assert ref in screen.SCREEN_SOURCE, f"SCREEN_SOURCE does not name {ref!r}: re-port, or regenerate the goldens"
    assert screen.SCREEN_COMPLETE is True


def test_the_long_run_cases_finish_inside_a_bound_a_runaway_pattern_would_break():
    slow = []
    for c in _goldens()["cases"]:
        if c["group"] != "perf":
            continue
        started = time.perf_counter()
        screen.leakage_test(c["pattern"])
        took = time.perf_counter() - started
        if took > PERF_BOUND_S:
            slow.append((c["id"], round(took, 1)))
    assert not slow, f"case, seconds: {slow}"
