"""A sweep-filed Investigate is not flagged for the sha it was filed about (, ).

completed-not-committed-sweep files an Investigate for a goal whose commit sits on an
open pull request or on no remote branch. That Investigate's description names the
commit and the pull request's head ("PR head sha: <sha>"), and the Body that closes it
quotes them again in its note. extract_commit_shas used to credit the Investigate with
those shas as ITS deliverable, so the completed Investigate was flagged in turn, got an
Investigate of its own, and so on for as long as the pull request stayed open. Measured
on Zak-Code PR 990 (head 46fdcedb72be): six goals in two chains each extracted that one
head. own_shas could not stop it (the head's commit message names no goal) and the
held-head lease is keyed on the flagged goal id, which is new at every link.

The fix is an eligibility exclusion (guard-4055): the shas the sweep's OWN filing text
names are not credited to the Investigate it filed. These tests drive the production
path (real writer -> stored goal -> extract_commit_shas -> classify_stranded /
classify_goal) rather than hand-built descriptions alone, because the reader parses what
the writer wrote and a drift between the two reopens the chain without any failure
(guard-920). Every exclusion carries its positive control: the same text on a goal the
sweep did not file is still attributed.
"""

from __future__ import annotations

import datetime
import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_spec = importlib.util.spec_from_file_location(
    "cnc_inherited_sha", CORE_SCRIPTS / "completed-not-committed-sweep.py")
cnc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cnc)

HEAD = "46fdcedb72be19d7db31252f97ccc86d0ef648fa"        # a pull request's tip; its message names no goal
GOAL_SHA = "7896aa5470fd203e07798ac373b45448063ee75d"    # the flagged goal's own commit, NOT the tip
OWN_SHA = "89abcdef0123456789abcdef0123456789abcdef"     # a commit the Investigate itself authored
LOCAL_SHA = "5c1f0a9e2b7d4c3a8e6f1b0d9a7c5e3f1a2b4c6d"   # tier 1: a commit on no remote branch
ROOT = "g-363-244"
PR_URL = "https://example.invalid/pull/539"
NOW = datetime.datetime(2026, 11, 2, 12, 0, 0)
NOTE = (f"PR #539 is a draft held on purpose, head sha {HEAD[:12]}. The flagged goal's "
        f"commit {GOAL_SHA[:12]} is on the branch; nothing was merged.")


class _CapturingRT:
    """Stands in for the daemon runtime so _file_investigate composes its body
    without filing a real goal."""

    def __init__(self):
        self.bodies = []

    def aspirations_add_goal(self, asp_id, body, source=None):
        self.bodies.append(body)
        return {"id": "g-115-9999"}


def _pr_record(head=HEAD):
    """The probe record probe_sha_pull_request emits, field for field."""
    return {"state": "OPEN", "number": 539, "url": PR_URL, "title": "privacy",
            "created_at": "2026-10-30T06:00:00", "merge_commit_sha": None,
            "draft": True, "body": "HOLD: do not merge until the PROD executor lands",
            "head_sha": head}


def _root(source="world", sha=GOAL_SHA):
    """A completed goal whose recorded commit sits on a remote branch."""
    return {"id": ROOT, "_source": source, "_aspiration_id": "asp-363",
            "status": "completed", "completed_at": "2026-11-01T06:00:00",
            "title": "privacy controls",
            "verification": {"outcomes": [f"commit {sha}"]}}


def _stranded_entry(source="world"):
    """A stranded_open_pr entry for the root, built by the PRODUCTION path."""
    entry = cnc.classify_stranded(
        _root(source), NOW,
        sha_status={GOAL_SHA: True},        # on a remote branch
        default_status={GOAL_SHA: False},   # but not the default branch
        pr_status={GOAL_SHA: _pr_record()})
    assert entry is not None and entry["reason"] == "stranded_open_pr"
    return entry


def _filed(entry, monkeypatch):
    rt = _CapturingRT()
    monkeypatch.setattr(cnc, "_rt", rt)
    cnc._file_investigate(entry)
    assert len(rt.bodies) == 1
    return rt.bodies[0]


def _closed_investigate(body, note):
    """The goal the store holds once a Body closes the filed Investigate: the body
    the real writer composed, completed, carrying that Body's note."""
    return {"id": "g-115-9001", "_source": "world", "_aspiration_id": "asp-115",
            "status": "completed", "completed_at": "2026-11-02T06:00:00",
            "work_class": "framework", "title": body["title"],
            "origin_signal": body["origin_signal"],
            "description": body["description"], "outcome_note": note}


def _classify(goal):
    """Tier 2 over probe maps that flag any of the shas above on an open draft."""
    shas = (HEAD, GOAL_SHA, OWN_SHA)
    return cnc.classify_stranded(
        goal, NOW,
        sha_status={s: True for s in shas},
        default_status={s: False for s in shas},
        pr_status={s: _pr_record() for s in shas})


# ── the exclusion, round trip through the real writer ───────────────────────

def test_the_reader_finds_every_sha_the_writer_names(monkeypatch):
    """Pins the writer/reader pair: the quoted commit AND the pull request's tip."""
    inv = _closed_investigate(_filed(_stranded_entry(), monkeypatch), NOTE)
    assert set(cnc._filed_about_shas(inv)) == {HEAD, GOAL_SHA}


def test_a_closed_investigate_is_not_credited_with_the_shas_it_was_filed_about(monkeypatch):
    inv = _closed_investigate(_filed(_stranded_entry(), monkeypatch), NOTE)
    assert cnc.extract_commit_shas(inv) == []


def test_the_chain_stops_at_the_investigate(monkeypatch):
    """The root is flagged (asserted in _stranded_entry); the Investigate filed for it
    is not, so no second Investigate is owed while the pull request stays open."""
    inv = _closed_investigate(_filed(_stranded_entry(), monkeypatch), NOTE)
    assert _classify(inv) is None


@pytest.mark.parametrize("signal", [
    None, "", "idea:quoting-a-sha", "investigate:defer-drift-g-363-244"])
def test_the_same_goal_the_sweep_did_not_file_is_still_flagged(monkeypatch, signal):
    """Positive control: identical text and note, a signal that is not the sweep's."""
    body = _filed(_stranded_entry(), monkeypatch)
    goal = dict(_closed_investigate(body, NOTE), origin_signal=signal)
    entry = _classify(goal)
    assert entry is not None and entry["reason"] == "stranded_open_pr"
    assert HEAD in entry["shas_off_default"]


def test_an_investigate_that_cites_a_commit_it_authored_keeps_it(monkeypatch):
    note = NOTE + f" The fix is commit {OWN_SHA}."
    inv = _closed_investigate(_filed(_stranded_entry(), monkeypatch), note)
    assert cnc.extract_commit_shas(inv) == [OWN_SHA]
    entry = _classify(inv)
    assert entry is not None and entry["shas_off_default"] == [OWN_SHA]


@pytest.mark.parametrize("quoted", [
    HEAD, HEAD[:12], HEAD[:7], HEAD.upper(), HEAD[:7].upper()])
def test_the_note_may_quote_the_sha_short_or_in_capitals(monkeypatch, quoted):
    inv = _closed_investigate(_filed(_stranded_entry(), monkeypatch),
                              f"head sha {quoted}")
    assert cnc.extract_commit_shas(inv) == []


def test_an_owner_qualified_signal_is_read_too(monkeypatch):
    """An agent-queue goal files under <prefix><agent>-<goal-id>; the prefix still leads."""
    monkeypatch.setenv("MIND_AGENT", "alpha")
    body = _filed(_stranded_entry(source="agent"), monkeypatch)
    assert body["origin_signal"] == f"{cnc.STRANDED_SIGNAL_PREFIX}alpha-{ROOT}"
    inv = _closed_investigate(body, NOTE)
    assert cnc.extract_commit_shas(inv) == []


def test_a_sha_the_flagged_goal_wrote_in_capitals_is_matched_in_lowercase(monkeypatch):
    """The writer quotes a token as the flagged goal wrote it; a Body's note may not."""
    upper = GOAL_SHA.upper()
    entry = cnc.classify_stranded(
        _root(sha=upper), NOW,
        sha_status={upper: True}, default_status={upper: False},
        pr_status={upper: _pr_record()})
    assert entry is not None and entry["shas_off_default"] == [upper]
    body = _filed(entry, monkeypatch)
    assert f"'{upper}'" in body["description"]
    inv = _closed_investigate(body, f"commit {GOAL_SHA[:12]}")
    assert cnc.extract_commit_shas(inv) == []


def test_a_short_sha_the_flagged_goal_cited_is_matched_by_the_full_sha_in_the_note(monkeypatch):
    """The other direction: the filing names a short token, the note quotes it whole."""
    short = GOAL_SHA[:7]
    entry = cnc.classify_stranded(
        _root(sha=short), NOW,
        sha_status={short: True}, default_status={short: False},
        pr_status={short: _pr_record()})
    assert entry is not None and entry["shas_off_default"] == [short]
    body = _filed(entry, monkeypatch)
    inv = _closed_investigate(body, f"commit {GOAL_SHA}")
    assert cnc.extract_commit_shas(inv) == []


# ── the committed-not-pushed lane files the same way ────────────────────────

def test_the_local_only_lane_is_covered_too(monkeypatch):
    entry = cnc.classify_goal(_root(sha=LOCAL_SHA), NOW,
                              sha_status={LOCAL_SHA: False})
    assert entry is not None and entry["reason"] == "committed_not_pushed"
    body = _filed(entry, monkeypatch)
    assert body["origin_signal"].startswith("investigate:completed-not-committed-")
    inv = _closed_investigate(body, f"commit {LOCAL_SHA[:10]} is local only; push deferred")
    assert cnc.extract_commit_shas(inv) == []
    # production probes every extracted token on its own, the short quote included
    status = {LOCAL_SHA: False, LOCAL_SHA[:10]: False}
    assert cnc.classify_goal(inv, NOW, sha_status=status) is None
    # positive control: the same record under a signal the sweep did not write
    other = dict(inv, origin_signal="idea:quoting-a-sha")
    flagged = cnc.classify_goal(other, NOW, sha_status=status)
    assert flagged is not None and flagged["shas_absent_local_only"] == [LOCAL_SHA[:10]]


# ── missing data never silences ─────────────────────────────────────────────

@pytest.mark.parametrize("desc", [None, 42, ""])
def test_a_sweep_signal_without_a_readable_description_changes_nothing(desc):
    goal = {"origin_signal": cnc.STRANDED_SIGNAL_PREFIX + ROOT, "description": desc,
            "outcome_note": f"commit {OWN_SHA}"}
    assert cnc.extract_commit_shas(goal) == [OWN_SHA]


def test_a_sweep_signal_without_a_description_key_changes_nothing():
    goal = {"origin_signal": cnc.STRANDED_SIGNAL_PREFIX + ROOT,
            "outcome_note": f"commit {OWN_SHA}"}
    assert cnc.extract_commit_shas(goal) == [OWN_SHA]
