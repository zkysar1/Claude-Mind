"""A stacked PR that merely INHERITED a sha must not be flagged ().

completed-not-committed-sweep tier 2 resolves the pull request carrying a
completed goal's off-default commit via GitHub's `commits/{sha}/pulls` endpoint
and names the MERGED-preferred, then OPEN, result. That endpoint returns EVERY
pull request whose head CONTAINS the sha — and on a stacked estate every branch
cut from a landed ref contains everything already on that ref. So the endpoint
can name an OPEN stacked PR for a sha whose real owner merged (or closed)
elsewhere, while the goal's deliverable has already shipped on the landing ref
under a rewritten (squash) sha. Measured 2026-11-26 (g-374-2501): sha 1e5e042c
returned open PRs 1029/1041/1057 only; its owner PR 1028 (CLOSED, own commits
include the sha) was not listed, and the deliverable had shipped as PR 1023's
squash 690cdf41eeaa on origin/dev. The sweep named stacked PR 1029 — whose own
commits are the single tip 8f1fc39b7d6d — and filed a stranded-PR Investigate
for work that had landed.

The fix (stacked_pr_inherits / apply_stacked_pr_inherited) is a THIRD carve-out
alongside benign_squash_merged and stranded_deploy_held, and it blesses only
when ALL three legs hold:
  1. landed_elsewhere non-empty AND probed (a landing-ref commit carries the
     goal's scope),
  2. the sha is NOT in the picked PR's own commit list (the PR inherited the
     sha through its base instead of authoring it),
  3. every line the sha ADDS is present at the landing ref (the content, not
     just the scope, shipped).

These tests drive the PURE helpers and the production wiring. The failure
direction of a carve-out is hiding a genuinely stranded deliverable, so the
larger share of cases below assert a blessing is REFUSED. Every control the
goal names carries a positive case: the same entry flagged when a leg fails."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_spec = importlib.util.spec_from_file_location(
    "cnc_stacked", CORE_SCRIPTS / "completed-not-committed-sweep.py")
cnc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cnc)

# The measured case. 1e5e042c is the flagged sha; PR 1029 is the stacked PR
# probe_sha_pull_request would have named (its own commits are the tip only).
SHA = "1e5e042c12b3"
PR_NUMBER = 1029
LANDING_REF = "origin/dev"
LANDING_HIT = "690cdf41eeaa fix(g-374-2501): the MCTS goal-reached test ..."
LANDED_ELSEWHERE = [LANDING_HIT]


def _entry(shas=None, pr_number=PR_NUMBER, reason="stranded_open_pr"):
    return {
        "goal_id": "g-374-2501",
        "reason": reason,
        "shas_off_default": shas or [SHA],
        "pull_request": {"number": pr_number, "state": "OPEN",
                         "url": "https://example.invalid/pull/1029"},
    }


# --- the fix itself --------------------------------------------------------

def test_inherited_sha_is_benign_not_stranded():
    """All three legs hold: scope shipped, sha not authored by the PR, lines
    present. This is the g-374-2501 case — it must stop being filed."""
    entry = cnc.apply_stacked_pr_inherited(
        _entry(), {"g-374-2501": True})
    assert entry["reason"] == "benign_stacked_pr_inherited", (
        "a stacked PR that inherited the sha while the deliverable shipped is "
        f"not stranded. Got: {entry['reason']}")


def test_inherited_entry_keeps_its_evidence():
    """A blessing is NOT a suppression: the shas, the named PR and the
    landed_elsewhere proof all stay on the entry so a wrong verdict is
    auditable instead of invisible."""
    entry = cnc.apply_stacked_pr_inherited(
        _entry(), {"g-374-2501": True})
    assert entry["shas_off_default"] == [SHA]
    assert entry["pull_request"]["number"] == PR_NUMBER
    assert entry["stacked_pr_inherited"] is True


def test_verdict_recorded_on_the_entry_even_when_refused():
    """The applicator records the injected verdict on every stranded entry, so
    a reader can tell 'blessed' from 'never probed' — the tri-state discipline
    the sibling probes in this file already follow."""
    entry = cnc.apply_stacked_pr_inherited(_entry(), {"g-374-2501": None})
    assert entry["reason"] == "stranded_open_pr"
    assert entry["stacked_pr_inherited"] is None
    assert cnc.apply_stacked_pr_inherited(
        _entry(), {"g-374-2501": False})["stacked_pr_inherited"] is False


def test_non_stranded_reason_is_untouched():
    """The applicator is scoped to stranded_open_pr only — a benign_squash_merged
    or deploy-held entry must never be re-judged by this lane."""
    entry = cnc.apply_stacked_pr_inherited(
        _entry(reason="benign_squash_merged"), {"g-374-2501": True})
    assert entry["reason"] == "benign_squash_merged"


# --- refusals: every uncertainty declines to bless -------------------------

def test_sha_in_pr_own_commits_stays_flagged():
    """CONTROL 1. The picked PR AUTHORED the sha — it is genuinely carrying the
    work, and the flag must survive. This is the case the sweep exists for."""
    entry = cnc.apply_stacked_pr_inherited(
        _entry(), {"g-374-2501": False})
    assert entry["reason"] == "stranded_open_pr", (
        "a sha in the PR's own commits is authorship, not inheritance — the "
        "genuine-strand signal must not be swallowed")
    assert entry["stacked_pr_inherited"] is False


def test_lines_absent_on_landing_ref_stays_flagged():
    """CONTROL 2. The scope shipped but the FLAGGED sha's own lines did not —
    a later same-scope commit may carry different content, so 'something with
    this name shipped' is not 'this work shipped'. Keep the flag."""
    entry = cnc.apply_stacked_pr_inherited(
        _entry(), {"g-374-2501": None})
    assert entry["reason"] == "stranded_open_pr", (
        "an undecidable line-presence leg keeps the flag — the blessing's "
        "failure direction hides real deliverable loss")


def test_empty_landed_elsewhere_stays_flagged():
    """No landing-ref scope match means the goal never shipped anywhere, so the
    inheritance premise is unproven — the predicate returns False (proven NOT
    inherited: the scope never shipped, so nothing was inherited FROM a landing
    ref). The first guard (empty landed_elsewhere) short-circuits before the
    probed check, so both an empty list and None with probed=False return False.
    Both False and None keep the flag; the applicator records which."""
    assert cnc.stacked_pr_inherits(
        [SHA], [], True, PR_NUMBER, None, {SHA: True}) is False
    assert cnc.stacked_pr_inherits(
        [SHA], None, False, PR_NUMBER, None, {SHA: True}) is False


def test_unprobed_landed_elsewhere_stays_flagged():
    """landed_elsewhere_probed is not True means the sweep never established
    the scope match — an absent probe is not a finding (verify-before-assuming
    rule 4)."""
    assert cnc.stacked_pr_inherits(
        [SHA], LANDED_ELSEWHERE, False, PR_NUMBER, None, {SHA: True}) is None


def test_no_pr_number_stays_flagged():
    """A tier-2 entry with no pull request cannot be inheritance-tested; the
    builder withholds the verdict (None), so the flag survives. The applicator
    itself trusts the injected verdict — the gate lives in the builder, which
    only probes entries that carry a PR number."""
    entry = _entry(pr_number=None)
    entry["landed_elsewhere"] = LANDED_ELSEWHERE
    entry["landed_elsewhere_probed"] = True
    # builder gate: no PR number -> None, forge untouched
    status = cnc.build_stacked_pr_inherit_status(
        [entry], ["/repos/stacked-fixture"], {"/repos/stacked-fixture": LANDING_REF})
    assert status["g-374-2501"] is None
    applied = cnc.apply_stacked_pr_inherited(entry, status)
    assert applied["reason"] == "stranded_open_pr"


def test_no_off_default_shas_stays_flagged():
    """Nothing to test inheritance on — the verdict is undecidable."""
    assert cnc.stacked_pr_inherits(
        [], LANDED_ELSEWHERE, True, PR_NUMBER, None, {}) is None


# --- the pure predicate, leg by leg ---------------------------------------

def test_predicate_blesses_only_when_all_legs_hold():
    bless = cnc.stacked_pr_inherits(
        [SHA], LANDED_ELSEWHERE, True, PR_NUMBER,
        {"8f1fc39b7d6d": None}, {SHA: True})
    assert bless is True
    # each leg failing alone withholds the blessing
    assert cnc.stacked_pr_inherits(
        [SHA], [], True, PR_NUMBER, None, {SHA: True}) is False
    assert cnc.stacked_pr_inherits(
        [SHA], LANDED_ELSEWHERE, True, PR_NUMBER, {SHA}, {SHA: True}) is False
    assert cnc.stacked_pr_inherits(
        [SHA], LANDED_ELSEWHERE, True, PR_NUMBER, None, {SHA: False}) is None
    assert cnc.stacked_pr_inherits(
        [SHA], LANDED_ELSEWHERE, True, PR_NUMBER, None, {SHA: None}) is None


def test_one_unexplained_sha_keeps_the_entry_stranded():
    """A goal stranded on two shas: one inherited, one authored. The authored
    sha must keep the whole entry visible — same conservative direction as
    all_merged_on_default's partial-explanation case."""
    bless = cnc.stacked_pr_inherits(
        [SHA, "aaaaaaaabbbbbbbb"], LANDED_ELSEWHERE, True, PR_NUMBER,
        {"8f1fc39b7d6d": None}, {SHA: True, "aaaaaaaabbbbbbbb": True})
    assert bless is True  # both inherited
    bless2 = cnc.stacked_pr_inherits(
        [SHA, "aaaaaaaabbbbbbbb"], LANDED_ELSEWHERE, True, PR_NUMBER,
        {"aaaaaaaabbbbbbbb": None}, {SHA: True, "aaaaaaaabbbbbbbb": True})
    assert bless2 is False  # one is authored — authorship keeps the flag


# --- the production probes (impure, injected) ------------------------------

def test_probe_added_lines_on_ref_verdicts():
    """The line-presence probe is the CONTENT leg. True when every added line
    is present, False when >=1 is absent, None when undecidable."""
    repo = "/repos/stacked-fixture"
    added_line = "    expect(state.keys(), intent.stateKeys())"

    def _fake_git(r, *args, timeout=15):
        if args[:2] == ("cat-file", "-e"):
            return (0, "") if str(r) == repo else (1, "")
        if args[:2] == ("diff", "--name-only"):
            return (0, "src/CellArchiveService.java")
        if args[:1] == ("show",) and args[1] == "--format=":
            return (0, f"+{added_line}")
        if args[:1] == ("show",) and args[1] == f"{LANDING_REF}:src/CellArchiveService.java":
            return (0, f"{added_line}")  # present
        return (1, "")

    real_git = cnc._git
    try:
        cnc._git = _fake_git
        assert cnc.probe_added_lines_on_ref(SHA, LANDING_REF, [repo]) is True
        # a line absent at the landing ref -> False (control 2)
        def _absent(r, *args, timeout=15):
            if args[:1] == ("show",) and args[1] == f"{LANDING_REF}:src/CellArchiveService.java":
                return (0, "    // the line was never carried here")
            return _fake_git(r, *args, timeout)
        cnc._git = _absent
        assert cnc.probe_added_lines_on_ref(SHA, LANDING_REF, [repo]) is False
        # a file absent at the landing ref -> None (undecidable)
        def _missing_file(r, *args, timeout=15):
            if args[:1] == ("show",) and args[1] == f"{LANDING_REF}:src/CellArchiveService.java":
                return (1, "")
            return _fake_git(r, *args, timeout)
        cnc._git = _missing_file
        assert cnc.probe_added_lines_on_ref(SHA, LANDING_REF, [repo]) is None
    finally:
        cnc._git = real_git


def test_probe_pr_own_commits_degrades_to_none():
    """The authorship probe returns a sha set, or None when the list cannot be
    read. None is NOT an empty set — an unreadable list is 'cannot tell'."""
    repo = "/repos/stacked-fixture"

    def _fake_gh(r, *args, timeout=30):
        return (0, '[{"sha": "8f1fc39b7d6d"}, {"sha": "422a5388741b"}]')
    real_gh = cnc._gh
    try:
        cnc._gh = _fake_gh
        assert cnc.probe_pr_own_commits(repo, PR_NUMBER) == {
            "8f1fc39b7d6d", "422a5388741b"}
        cnc._gh = lambda r, *args, timeout=30: (1, "")
        assert cnc.probe_pr_own_commits(repo, PR_NUMBER) is None
        cnc._gh = lambda r, *args, timeout=30: (0, "[]")
        assert cnc.probe_pr_own_commits(repo, PR_NUMBER) is None
        cnc._gh = lambda r, *args, timeout=30: (0, "not json")
        assert cnc.probe_pr_own_commits(repo, PR_NUMBER) is None
    finally:
        cnc._gh = real_gh


# --- the builder wires the legs together -----------------------------------

def test_builder_blesses_the_measured_case(monkeypatch):
    """End-to-end through build_stacked_pr_inherit_status: the measured 
    entry (sha inherited, lines present, scope shipped) comes out blessed, and
    the two control shapes (authored sha, absent lines) stay un-blessed."""
    entry = _entry()
    entry["landed_elsewhere"] = LANDED_ELSEWHERE
    entry["landed_elsewhere_probed"] = True

    def _fake_git(r, *args, timeout=15):
        if args[:2] == ("cat-file", "-e"):
            return (0, "") if str(r) == "/repos/stacked-fixture" else (1, "")
        if args[:2] == ("diff", "--name-only"):
            return (0, "src/CellArchiveService.java")
        if args[:1] == ("show",) and args[1] == "--format=":
            return (0, "+    expect(state.keys(), intent.stateKeys())")
        if args[:1] == ("show",) and args[1] == f"{LANDING_REF}:src/CellArchiveService.java":
            return (0, "    expect(state.keys(), intent.stateKeys())")
        return (1, "")
    monkeypatch.setattr(cnc, "_git", _fake_git)
    monkeypatch.setattr(
        cnc, "_gh",
        lambda r, *args, timeout=30: (0, '[{"sha": "8f1fc39b7d6d"}]'))
    status = cnc.build_stacked_pr_inherit_status(
        [entry], ["/repos/stacked-fixture"], {"/repos/stacked-fixture": LANDING_REF})
    assert status["g-374-2501"] is True


def test_builder_keeps_the_authored_sha_flagged(monkeypatch):
    """CONTROL 1 through the builder: when the sha IS in the PR's own commits,
    the verdict is False — the PR authored the work, so the flag survives."""
    entry = _entry()
    entry["landed_elsewhere"] = LANDED_ELSEWHERE
    entry["landed_elsewhere_probed"] = True
    monkeypatch.setattr(
        cnc, "_git",
        lambda r, *args, timeout=15: (0, "") if args[:2] == ("cat-file", "-e")
        else (1, ""))
    monkeypatch.setattr(
        cnc, "_gh",
        lambda r, *args, timeout=30: (0, f'[{{"sha": "{SHA}"}}]'))
    status = cnc.build_stacked_pr_inherit_status(
        [entry], ["/repos/stacked-fixture"], {"/repos/stacked-fixture": LANDING_REF})
    assert status["g-374-2501"] is False


def test_builder_keeps_absent_lines_flagged(monkeypatch):
    """CONTROL 2 through the builder: lines absent at the landing ref -> None,
    the flag survives."""
    entry = _entry()
    entry["landed_elsewhere"] = LANDED_ELSEWHERE
    entry["landed_elsewhere_probed"] = True

    def _fake_git(r, *args, timeout=15):
        if args[:2] == ("cat-file", "-e"):
            return (0, "") if str(r) == "/repos/stacked-fixture" else (1, "")
        if args[:2] == ("diff", "--name-only"):
            return (0, "src/CellArchiveService.java")
        if args[:1] == ("show",) and args[1] == "--format=":
            return (0, "+    expect(state.keys(), intent.stateKeys())")
        if args[:1] == ("show",) and args[1] == f"{LANDING_REF}:src/CellArchiveService.java":
            return (0, "    // never carried")
        return (1, "")
    monkeypatch.setattr(cnc, "_git", _fake_git)
    monkeypatch.setattr(
        cnc, "_gh",
        lambda r, *args, timeout=30: (0, '[{"sha": "8f1fc39b7d6d"}]'))
    status = cnc.build_stacked_pr_inherit_status(
        [entry], ["/repos/stacked-fixture"], {"/repos/stacked-fixture": LANDING_REF})
    assert status["g-374-2501"] is None


def test_builder_skips_entries_without_landed_elsewhere(monkeypatch):
    """Staging discipline: an entry with no landed_elsewhere (the deliverable
    never shipped anywhere) is not probed at all — the verdict is None and the
    forge is never touched."""
    entry = _entry()
    entry["landed_elsewhere"] = []
    entry["landed_elsewhere_probed"] = True
    calls = {"git": 0}

    def _counting_git(r, *args, timeout=15):
        calls["git"] += 1
        return (1, "")
    monkeypatch.setattr(cnc, "_git", _counting_git)
    monkeypatch.setattr(
        cnc, "_gh",
        lambda r, *args, timeout=30: (_ for _ in ()).throw(
            AssertionError("forge must not be probed without a scope match")))
    status = cnc.build_stacked_pr_inherit_status(
        [entry], ["/repos/stacked-fixture"], {"/repos/stacked-fixture": LANDING_REF})
    assert status["g-374-2501"] is None