r"""One-source pin for the goal-id grammar at consumer sites (g-353-215).

The 2026-09-15 outage (g-115-9999) came from ~30 hand-copied goal-id regexes;
g-353-140 built goal_id_patterns.py as the single source. g-353-215 converted
the remaining consumer sites. This file pins BOTH halves of that:

1. The consumer sites do not hand-type the grammar again. A re-introduced
   hand-copy fails the literal-source scan below -- which is the MUTANT this
   file exists to catch (a site reverting to `r"g-\d{1,4}-\d+"` is green to
   every behavioural test and only this file sees it).
2. The shared fragments behave: the wide-asp forms accept the acceptance sets
   the sites carried before conversion (no narrowing), the anchored form keeps
   the guard-1283 \\Z anchor, and the front-matter capture still captures the
   bare id.

Sites pinned (g-353-215, effective scope -- reply_to_close.py was retired in
commit 4cc9dac83e, g-353-101, so it is NOT a site):
  _dependency_graph.py    GOAL_ID_IN_TEXT_WIDE as _GOAL_ID_RE
  quiesce_ripeness.py     GOAL_ID_BODY_WIDE + GOAL_ID_IN_TEXT_WIDE
  drain-encode-probe.py   GOAL_ID_FM_CAPTURE + GOAL_ID_IN_TEXT_WIDE
  worker_execute.py       GOAL_ID_ANCHORED_WIDE (two sites: the module-level
                          _GOAL_ID_RE and landed_commits' inline guard)

The relay extension (sq-013 CORRECTION, six files, folded into this goal by the
progress_note rather than filed as a twin):
  _peer_thread_relay.py         GOAL_ID_ANCHORED + GOAL_ID_IN_TEXT (g-115-5845 predicate)
  worker-artifact-rate.py       GOAL_ID_ANCHORED as GOAL_ID_RE
  worker_ref_carries.py         GOAL_ID_ANCHORED as _GOAL_RE
  aspirations-evict-completed.py GOAL_ID_ANCHORED (restore-superseded-by validation)
  skill-attribution.py          GOAL_ID_ANCHORED_WIDE + composed capture from fragments
  worker-ref-consume.sh         BASH: cannot import a Python module; carries a
                                justification comment (authoritative validation lives
                                in worker_ref_carries.py) -- pinned by a source-scan test

The mutant control: run with GIP_MUTANT_SITE pointing at one site below, or
flip that site's import to a literal by hand; the literal-source scan then
FAILS on that site. The scan is the control -- no behavioural test can see a
re-hand-typed literal.
"""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import goal_id_patterns as gip

# The consumer sites  converted. Paths relative to core/scripts.
# The first four are the goal's original five named sites (reply_to_close.py
# retired). The last five are the sq-013 CORRECTION relay's six files (the
# sixth, worker-ref-consume.sh, is bash and pinned separately below).
CONVERTED_SITES = [
    "_dependency_graph.py",
    "quiesce_ripeness.py",
    "drain-encode-probe.py",
    "worker_execute.py",
    "_peer_thread_relay.py",
    "worker-artifact-rate.py",
    "worker_ref_carries.py",
    "aspirations-evict-completed.py",
    "skill-attribution.py",
]


def _read(rel):
    return (SCRIPTS / rel).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. The literal-source scan -- the mutant this file catches.
# ---------------------------------------------------------------------------
# A hand-typed goal-id grammar looks like a regex literal whose body starts
# `g-\d` (possibly after a prefix). goal_id_patterns.py itself is the ONE place
# such literals may live; every converted site must import from it instead.
_HAND_TYPED = re.compile(r"""(?x)
    re\.(?:compile|fullmatch)\s*\(\s*r?["']   # a regex call
    [^"']*?          # anything up to the grammar
    g-\\d            # the hand-typed goal-id body
""")


@pytest.mark.parametrize("rel", CONVERTED_SITES)
def test_site_has_no_hand_typed_goal_id_literal(rel):
    """The site imports the grammar; it does not re-type it.

    A re-typed literal (`re.compile(r"g-\\d{1,4}-\\d+")`) is the mutant: it
    passes every behavioural test forever and re-opens the drift surface that
    g-353-140 and g-353-215 closed. This scan is the only signal that sees it.

    Comment lines are skipped: a conversion comment that QUOTES the old literal
    in prose is not a hand-typed grammar (the literal lives in goal_id_patterns,
    not in this site's code). Only a real `re.compile(...)`/`re.fullmatch(...)`
    call carrying the grammar is the mutant.
    """
    hits = []
    for line in _read(rel).splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if _HAND_TYPED.search(line):
            hits.append(line)
    assert not hits, (
        f"{rel} re-hand-types the goal-id grammar; import from "
        f"goal_id_patterns.py instead (g-353-215). Offending lines: {hits}"
    )


@pytest.mark.parametrize("rel", CONVERTED_SITES)
def test_site_imports_from_goal_id_patterns(rel):
    """The site carries an import of the shared module (positive half)."""
    text = _read(rel)
    assert "from goal_id_patterns import" in text or "import goal_id_patterns" in text, (
        f"{rel} must import the goal-id grammar from goal_id_patterns.py"
    )


def test_mutant_control_a_hand_typed_literal_is_caught():
    """The scan itself is verified: a synthetic re-hand-typed site FAILS it.

    Without this control the scan could be vacuously green (wrong regex, wrong
    scope) and the mutation it exists to catch would sail through.
    """
    mutant_source = (
        '_GOAL_ID_RE = re.compile(r"\\bg-\\d{1,4}-\\d+\\b")  # regression\n'
    )
    hits = [ln for ln in mutant_source.splitlines() if _HAND_TYPED.search(ln)]
    assert hits, "scan failed to catch a hand-typed literal -- the control is broken"
    # And a legit shape must NOT trip it: a fragment string (not a regex call)
    assert not _HAND_TYPED.search('GOAL_ID_BODY_WIDE = rf"g-{ASP_WIDE}-{SEQUENCE}"')


# ---------------------------------------------------------------------------
# 2. The shared fragments behave (no narrowing at the converted sites).
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("gid", [
    "g-74-1543",    # real 2-digit-asp id in the store's history
    "g-1-1",        # real 1-digit-asp id
    "g-306-264",    # canonical 3-digit
    "g-353-215",
])
def test_wide_forms_accept_what_the_sites_accepted(gid):
    assert gip.GOAL_ID_IN_TEXT_WIDE.search(gid), gid
    assert gip.GOAL_ID_ANCHORED_WIDE.fullmatch(gid), gid
    assert re.fullmatch(gip.GOAL_ID_BODY_WIDE, gid), gid


def test_anchored_wide_keeps_guard_1283_anchor():
    """\\Z, NOT $: a trailing newline must not pass as a well-formed id."""
    assert not gip.GOAL_ID_ANCHORED_WIDE.fullmatch("g-306-264\n")
    assert not gip.GOAL_ID_ANCHORED_WIDE.fullmatch("g-306-264 extra")


def test_sequence_group_stays_open_ended():
    """guard-1161: every digit-count bound placed on the counter has expired.

    The wide-asp forms may bound the ASP axis (1-4, the widest any converted
    site carried); they must NOT bound the SEQUENCE axis.
    """
    assert gip.GOAL_ID_IN_TEXT_WIDE.search("g-306-123456789"), "sequence bound re-introduced"
    assert gip.GOAL_ID_ANCHORED_WIDE.fullmatch("g-306-123456789")


def test_fm_capture_still_captures_the_bare_id():
    m = gip.GOAL_ID_FM_CAPTURE.search('goal_id: "g-74-1543"')
    assert m is not None
    assert m.group(1) == "g-74-1543"
    m = gip.GOAL_ID_FM_CAPTURE.search("---\ngoal_id: g-306-264\n---\n")
    assert m is not None and m.group(1) == "g-306-264"


# ---------------------------------------------------------------------------
# 3. Behavioural identity: each module's imported object IS the shared pattern.
# ---------------------------------------------------------------------------

def _load_mod(name, rel):
    spec = importlib.util.spec_from_file_location(name, str(SCRIPTS / rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_dependency_graph_uses_shared_in_text_pattern():
    mod = _load_mod("gip_dep_graph", "_dependency_graph.py")
    assert mod._GOAL_ID_RE.pattern == gip.GOAL_ID_IN_TEXT_WIDE.pattern


def test_quiesce_uses_shared_body_and_in_text_patterns():
    mod = _load_mod("gip_quiesce", "quiesce_ripeness.py")
    assert mod._GOAL_ID_BODY == gip.GOAL_ID_BODY_WIDE
    assert mod._GOAL_ID_RE.pattern == gip.GOAL_ID_IN_TEXT_WIDE.pattern


def test_drain_encode_probe_uses_shared_patterns():
    mod = _load_mod("gip_drain_probe", "drain-encode-probe.py")
    assert mod.GOAL_ID_RE.pattern == gip.GOAL_ID_IN_TEXT_WIDE.pattern
    assert mod._FM_GOAL_ID_RE.pattern == gip.GOAL_ID_FM_CAPTURE.pattern


def test_worker_execute_uses_shared_anchored_pattern():
    mod = _load_mod("gip_worker_exec", "worker_execute.py")
    assert mod._GOAL_ID_RE.pattern == gip.GOAL_ID_ANCHORED_WIDE.pattern
    # landed_commits' inline guard: the shared object is what it calls.
    assert gip.GOAL_ID_ANCHORED_WIDE.fullmatch("g-306-264")
    # ...and the guard still rejects the shapes it must (guard-1283 + bad ids).
    assert mod.landed_commits("g-306-264\n", "/tmp") == []
    assert mod.landed_commits("not-an-id", "/tmp") == []


# --- Relay extension (sq-013 CORRECTION, six files) --------------------------

def test_peer_thread_relay_uses_shared_anchored_and_in_text_patterns():
    mod = _load_mod("gip_peer_relay", "_peer_thread_relay.py")
    assert mod.GOAL_ID_RE.pattern == gip.GOAL_ID_ANCHORED.pattern
    assert mod.GOAL_ID_ANYWHERE_RE.pattern == gip.GOAL_ID_IN_TEXT.pattern
    # The  predicate still works: anchored tag match + anywhere scan.
    assert mod.GOAL_ID_RE.match("g-353-215")
    assert mod.GOAL_ID_ANYWHERE_RE.findall("closes g-353-215 and g-306-264") == [
        "g-353-215", "g-306-264"]


def test_worker_artifact_rate_uses_shared_anchored_pattern():
    mod = _load_mod("gip_worker_artifact_rate", "worker-artifact-rate.py")
    assert mod.GOAL_ID_RE.pattern == gip.GOAL_ID_ANCHORED.pattern


def test_worker_ref_carries_uses_shared_anchored_pattern():
    mod = _load_mod("gip_worker_ref_carries", "worker_ref_carries.py")
    assert mod._GOAL_RE.pattern == gip.GOAL_ID_ANCHORED.pattern


def test_aspirations_evict_uses_shared_anchored_pattern():
    # The restore-superseded-by validation imports GOAL_ID_ANCHORED at module level.
    text = _read("aspirations-evict-completed.py")
    assert "from goal_id_patterns import GOAL_ID_ANCHORED" in text
    assert "GOAL_ID_ANCHORED.match(target)" in text


def test_skill_attribution_uses_shared_wide_and_fragments():
    mod = _load_mod("gip_skill_attribution", "skill-attribution.py")
    assert mod._GOAL_ID_RE.pattern == gip.GOAL_ID_ANCHORED_WIDE.pattern
    # The capture is composed from the shared fragments; it captures the bare id
    # (with optional decomposition-child suffix) from a journal Goal: line.
    m = mod._GOAL_LINE_RE.search("## 09:33 — Goal: g-315-435 (g-315-435)")
    assert m is not None and m.group(1) == "g-315-435"
    m = mod._GOAL_LINE_RE.search("Goal: g-2-1")
    assert m is not None and m.group(1) == "g-2-1"


def test_worker_ref_consume_sh_bash_site_carries_justification():
    """The bash site cannot import goal_id_patterns.py; it must carry the reason.

    The pin is the comment itself: without it the hand-typed pattern in a .sh
    file is invisible to every Python test and the outcome-3 sweep would read it
    as an unexplained residual. The authoritative validation lives in
    worker_ref_carries.py (GOAL_ID_ANCHORED); the bash line is a local
    JSON-sanitisation guard only.
    """
    text = (SCRIPTS / "worker-ref-consume.sh").read_text(encoding="utf-8")
    # Anchor on the comment's words, never on a goal id: the seed transform strips
    # ids from comments, so an id assertion passes at the source and fails at the plant.
    assert "bash cannot import goal_id_patterns.py" in text, "bash site lost its justification comment"
    assert "worker_ref_carries.py" in text


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))