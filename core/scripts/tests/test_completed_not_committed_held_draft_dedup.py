"""A held DRAFT pull request is not re-filed while its head is unchanged ().

completed-not-committed-sweep's stranded lane dedups on an OPEN Investigate only
(`_existing_investigate`: pending / in-progress). When a Body completes that
Investigate with the verdict "the pull request is a draft by design", nothing the
sweep reads remains, the pull request is still an open draft, and the next sweep
files an identical HIGH Investigate. A Body then repeats a full work unit.

Measured origin: g-363-244 / PR 539 (a draft held on purpose, head 6b0d7b6e04).
The 2026-10-28 sweep filed g-115-13533; the 2026-10-30 sweep dedup-skipped it
while it was open; it was then concluded a false positive; the PR stayed an open
draft; the next sweep would have re-filed it.

The fix is a lease, not a permanent silence (guard-3419): a COMPLETED Investigate
under the same key suppresses the re-filing only while the pull request is an
OPEN DRAFT and its CURRENT head sha is named in that Investigate's description.
These tests pin both halves: the suppression, and every condition that releases
it. They drive the production path (probe record -> classify_stranded -> filing
-> dedup -> main) rather than hand-built entries alone, because the same sweep's
entry["pull_request"] is rebuilt FIELD BY FIELD and a dropped field has made a
whole fork inert in production twice (g-115-6295, g-306-304; guard-920).
"""

from __future__ import annotations

import datetime
import importlib.util
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_spec = importlib.util.spec_from_file_location(
    "cnc_held_draft", CORE_SCRIPTS / "completed-not-committed-sweep.py")
cnc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cnc)

HEAD = "6b0d7b6e04d239c843e0f4576f2909cd2f1efa3e"
MOVED_HEAD = "0123456789abcdef0123456789abcdef01234567"
GOAL_SHA = "7896aa5470fd203e07798ac373b45448063ee75d"   # a goal commit, NOT the tip
FLAGGED = "g-363-244"
PR_URL = "https://example.invalid/pull/539"


class _CapturingRT:
    """Stands in for the daemon runtime so _file_investigate composes its body
    without filing a real goal."""

    def __init__(self):
        self.bodies = []

    def aspirations_add_goal(self, asp_id, body, source=None):
        self.bodies.append(body)
        return {"id": "g-115-9999"}


def _pr_record(head=HEAD, draft=True, state="OPEN", created_at="2026-10-30T06:00:00"):
    """The probe record probe_sha_pull_request emits, field for field."""
    return {"state": state, "number": 539, "url": PR_URL, "title": "privacy",
            "created_at": created_at, "merge_commit_sha": None,
            "draft": draft, "body": "HOLD: do not merge until the PROD executor lands",
            "head_sha": head}


def _goal(now=None):
    """A completed world goal whose recorded commit sits on a remote branch."""
    return {
        "id": FLAGGED, "_source": "world", "_aspiration_id": "asp-363",
        "status": "completed", "completed_at": "2026-11-01T06:00:00",
        "title": "privacy controls",
        "verification": {"outcomes": [f"commit {GOAL_SHA}"]},
    }


def _entry(**pr_kw):
    """A stranded_open_pr entry built by the PRODUCTION path."""
    now = datetime.datetime(2026, 11, 2, 12, 0, 0)
    entry = cnc.classify_stranded(
        _goal(), now,
        sha_status={GOAL_SHA: True},        # on a remote branch
        default_status={GOAL_SHA: False},   # but not the default branch
        pr_status={GOAL_SHA: _pr_record(**pr_kw)})
    assert entry is not None and entry["reason"] == "stranded_open_pr"
    return entry


def _filed_body(entry, monkeypatch):
    rt = _CapturingRT()
    monkeypatch.setattr(cnc, "_rt", rt)
    cnc._file_investigate(entry)
    assert len(rt.bodies) == 1
    return rt.bodies[0]


def _as_goal(body, status, gid="g-115-9001"):
    """Wrap a filed body as a stored goal carrying the given status."""
    return {"id": gid, "status": status,
            "origin_signal": body["origin_signal"],
            "description": body["description"]}


# ── the suppression, round trip through the real writer ─────────────────────

def test_completed_investigate_suppresses_an_unchanged_held_draft(monkeypatch):
    """file -> a Body completes it -> the next sweep sees the same tip."""
    body = _filed_body(_entry(), monkeypatch)
    done = _as_goal(body, "completed")
    assert cnc._completed_investigate_for_held_head(_entry(), [done]) == "g-115-9001"


def test_a_moved_head_files_again(monkeypatch):
    body = _filed_body(_entry(), monkeypatch)
    done = _as_goal(body, "completed")
    assert cnc._completed_investigate_for_held_head(
        _entry(head=MOVED_HEAD), [done]) is None


def test_the_filed_description_names_the_head(monkeypatch):
    body = _filed_body(_entry(), monkeypatch)
    assert f"PR head sha: {HEAD}." in body["description"]


def test_an_entry_without_a_head_names_none(monkeypatch):
    body = _filed_body(_entry(head=None), monkeypatch)
    assert "PR head sha" not in body["description"]


# ── every condition that releases the lease ─────────────────────────────────

def test_a_pull_request_that_left_draft_is_not_suppressed(monkeypatch):
    done = _as_goal(_filed_body(_entry(), monkeypatch), "completed")
    assert cnc._completed_investigate_for_held_head(
        _entry(draft=False), [done]) is None


def test_a_closed_or_merged_pull_request_is_not_suppressed(monkeypatch):
    done = _as_goal(_filed_body(_entry(), monkeypatch), "completed")
    for state in ("CLOSED", "MERGED"):
        entry = _entry()
        entry["pull_request"]["state"] = state
        assert cnc._completed_investigate_for_held_head(entry, [done]) is None


def test_an_unreadable_head_is_not_suppressed(monkeypatch):
    """No evidence the tip is unchanged -> file. Missing data never silences."""
    done = _as_goal(_filed_body(_entry(), monkeypatch), "completed")
    assert cnc._completed_investigate_for_held_head(_entry(head=None), [done]) is None
    assert cnc._completed_investigate_for_held_head(_entry(head=""), [done]) is None


def test_only_a_completed_investigate_counts(monkeypatch):
    """A skipped or expired Investigate reached no verdict; an open one is the
    existing dedup's business, not this lease's."""
    body = _filed_body(_entry(), monkeypatch)
    for status in ("pending", "in-progress", "skipped", "expired", "superseded",
                   "blocked"):
        assert cnc._completed_investigate_for_held_head(
            _entry(), [_as_goal(body, status)]) is None, status


def test_another_goals_investigate_does_not_suppress(monkeypatch):
    """The lease is per flagged goal: same tip text, different origin_signal."""
    body = _filed_body(_entry(), monkeypatch)
    other = _as_goal(body, "completed")
    other["origin_signal"] = cnc.qualified_signal(
        cnc.STRANDED_SIGNAL_PREFIX, "g-363-999", "world")
    assert cnc._completed_investigate_for_held_head(_entry(), [other]) is None


def test_the_committed_not_pushed_lane_does_not_suppress(monkeypatch):
    """The two lanes dedup independently ()."""
    body = _filed_body(_entry(), monkeypatch)
    other_lane = _as_goal(body, "completed")
    other_lane["origin_signal"] = cnc.qualified_signal(
        "investigate:completed-not-committed-", FLAGGED, "world")
    assert cnc._completed_investigate_for_held_head(_entry(), [other_lane]) is None


# ── an Investigate filed before the head was recorded ───────────────────────

def _legacy_description(shas):
    """The shape the sweep wrote before this change: no 'PR head sha' sentence,
    only the goal's own stranded commits."""
    return (f"completed-not-committed-sweep tier 2 flagged {FLAGGED} "
            f"('privacy controls', source=world, completed 48.0h ago). "
            f"Commit(s) on a remote branch but NOT on the repository's default "
            f"branch: {shas}. Pull request #539 ({PR_URL}) is still OPEN as a "
            f"DRAFT after 54.0h. g-115-3471 stranded-on-unmerged-branch class.")


def test_a_legacy_description_that_names_the_head_as_a_goal_commit_suppresses():
    legacy = {"id": "g-115-13533", "status": "completed",
              "origin_signal": cnc.qualified_signal(
                  cnc.STRANDED_SIGNAL_PREFIX, FLAGGED, "world"),
              "description": _legacy_description([HEAD])}
    assert cnc._completed_investigate_for_held_head(_entry(), [legacy]) == "g-115-13533"


def test_a_legacy_description_that_does_not_name_the_head_files_again():
    legacy = {"id": "g-115-13533", "status": "completed",
              "origin_signal": cnc.qualified_signal(
                  cnc.STRANDED_SIGNAL_PREFIX, FLAGGED, "world"),
              "description": _legacy_description([GOAL_SHA])}
    assert cnc._completed_investigate_for_held_head(_entry(), [legacy]) is None


# ── the record shape carries the field everywhere (guard-920 / rb-5235) ─────

def test_head_sha_survives_the_entry_classify_stranded_builds():
    """classify_stranded rebuilds entry["pull_request"] field by field. A test
    that hand-builds the entry would stay green while this field was dropped and
    the whole lease was inert in production."""
    assert _entry()["pull_request"]["head_sha"] == HEAD


def test_unavailable_record_carries_the_head_key():
    assert "head_sha" in cnc._PR_UNAVAILABLE
    assert cnc._PR_UNAVAILABLE["head_sha"] is None


def _probe(monkeypatch, payload):
    monkeypatch.setattr(cnc, "_git", lambda repo, *a, **k: (0, ""))
    monkeypatch.setattr(cnc, "_gh", lambda repo, *a, **k: (0, json.dumps(payload)))
    return cnc.probe_sha_pull_request(GOAL_SHA, ["repo"])


def test_the_probe_reads_the_head_from_the_forge_payload(monkeypatch):
    rec = _probe(monkeypatch, [{
        "number": 539, "state": "open", "draft": True, "html_url": PR_URL,
        "title": "privacy", "created_at": "2026-10-30T06:00:00",
        "merge_commit_sha": None, "merged_at": None, "body": "HOLD",
        "head": {"sha": HEAD, "ref": "g-363-189-privacy"}}])
    assert rec["state"] == "OPEN" and rec["draft"] is True
    assert rec["head_sha"] == HEAD


def test_a_payload_without_a_head_yields_none_not_a_crash(monkeypatch):
    rec = _probe(monkeypatch, [{
        "number": 539, "state": "open", "draft": True, "html_url": PR_URL,
        "title": "privacy", "created_at": "2026-10-30T06:00:00",
        "merge_commit_sha": None, "merged_at": None, "body": "HOLD"}])
    # The record must still describe the pull request: a missing head costs the
    # lease, never the whole probe result (an UNAVAILABLE record reads as "no PR").
    assert rec["state"] == "OPEN" and rec["draft"] is True and rec["number"] == 539
    assert rec["head_sha"] is None


# ── main(): the wiring, not just the predicate ──────────────────────────────

def _run_main(monkeypatch, capsys, queue, pr_record, rt, output="json"):
    """Drive main() with every impure collaborator stubbed. The flagged goal is
    completed 48h ago and its PR is 40h old, so it classifies as stranded_open_pr
    on any run date. Returns the parsed report for json, the raw text for human."""
    now = datetime.datetime.now()
    fmt = lambda hours: (now - datetime.timedelta(hours=hours)).isoformat(
        timespec="seconds")
    goal = _goal()
    goal["completed_at"] = fmt(48)
    pr = dict(pr_record, created_at=fmt(40))
    monkeypatch.delenv("PRODUCT_REPO_ROOT", raising=False)
    monkeypatch.setattr(cnc, "_read_goals",
                        lambda source: [goal] + list(queue) if source == "world" else [])
    monkeypatch.setattr(cnc, "discover_candidate_repos", lambda: [])
    monkeypatch.setattr(cnc, "build_sha_status", lambda goals, repos: {GOAL_SHA: True})
    monkeypatch.setattr(cnc, "build_sha_goalid_owners", lambda shas, repos: {})
    monkeypatch.setattr(cnc, "build_goalid_status", lambda *a, **k: {})
    monkeypatch.setattr(cnc, "build_superseded_status", lambda shas, repos: {})
    monkeypatch.setattr(cnc, "split_repo_names", lambda *a, **k: [])
    monkeypatch.setattr(cnc, "build_reachability_status", lambda *a, **k: {})
    monkeypatch.setattr(cnc, "build_default_status",
                        lambda shas, repos, refs: {s: False for s in shas})
    monkeypatch.setattr(cnc, "build_pr_status",
                        lambda shas, repos: {s: dict(pr) for s in shas})
    monkeypatch.setattr(cnc, "build_deploy_hold_status", lambda *a, **k: {})
    monkeypatch.setattr(cnc, "build_backport_status", lambda *a, **k: {})
    monkeypatch.setattr(cnc, "build_landed_elsewhere_status", lambda *a, **k: {})
    monkeypatch.setattr(cnc, "_rt", rt)
    monkeypatch.setattr(sys, "argv", ["completed-not-committed-sweep.py",
                                      "--apply", "--no-fetch", "--output", output])
    assert cnc.main() == 0
    text = capsys.readouterr().out
    return json.loads(text) if output == "json" else text


def test_main_files_once_when_nothing_is_on_record(monkeypatch, capsys):
    """The control: the harness reaches the filing path and records the head."""
    rt = _CapturingRT()
    out = _run_main(monkeypatch, capsys, [], _pr_record(), rt)
    assert out["stranded_count"] == 1
    assert out["investigate_created"] == ["g-115-9999"]
    assert out["investigate_suppressed"] == []
    assert f"PR head sha: {HEAD}." in rt.bodies[0]["description"]


def test_main_does_not_refile_a_held_draft_after_its_investigate_completed(
        monkeypatch, capsys):
    first = _CapturingRT()
    _run_main(monkeypatch, capsys, [], _pr_record(), first)
    done = _as_goal(first.bodies[0], "completed")
    second = _CapturingRT()
    out = _run_main(monkeypatch, capsys, [done], _pr_record(), second)
    assert out["stranded_count"] == 1
    assert out["investigate_created"] == [] and second.bodies == []
    assert len(out["investigate_suppressed"]) == 1
    row = out["investigate_suppressed"][0]
    assert row["goal_id"] == FLAGGED and row["pull_request"] == 539
    assert row["head_sha"] == HEAD and row["completed_investigate"] == "g-115-9001"
    assert "held draft" in row["reason"] and "COMPLETED" in row["reason"]


def test_main_files_again_once_the_head_moves(monkeypatch, capsys):
    first = _CapturingRT()
    _run_main(monkeypatch, capsys, [], _pr_record(), first)
    done = _as_goal(first.bodies[0], "completed")
    second = _CapturingRT()
    out = _run_main(monkeypatch, capsys, [done], _pr_record(head=MOVED_HEAD), second)
    assert out["investigate_created"] == ["g-115-9999"]
    assert out["investigate_suppressed"] == []
    assert f"PR head sha: {MOVED_HEAD}." in second.bodies[0]["description"]


def test_main_files_again_for_a_non_draft(monkeypatch, capsys):
    first = _CapturingRT()
    _run_main(monkeypatch, capsys, [], _pr_record(draft=False), first)
    done = _as_goal(first.bodies[0], "completed")
    second = _CapturingRT()
    out = _run_main(monkeypatch, capsys, [done], _pr_record(draft=False), second)
    assert out["investigate_created"] == ["g-115-9999"]
    assert out["investigate_suppressed"] == []


def test_main_still_dedups_on_an_open_investigate(monkeypatch, capsys):
    """Unchanged behaviour: an open Investigate suppresses through the original
    check and is NOT reported as a held-draft suppression."""
    first = _CapturingRT()
    _run_main(monkeypatch, capsys, [], _pr_record(), first)
    open_one = _as_goal(first.bodies[0], "pending")
    second = _CapturingRT()
    out = _run_main(monkeypatch, capsys, [open_one], _pr_record(), second)
    assert out["investigate_created"] == [] and second.bodies == []
    assert out["investigate_suppressed"] == []


def test_main_human_report_names_the_suppression(monkeypatch, capsys):
    """The human report is the one an operator reads. It must name the held draft,
    its unchanged head and the Investigate that settled it, or a quiet sweep is
    indistinguishable from a blind one."""
    first = _CapturingRT()
    _run_main(monkeypatch, capsys, [], _pr_record(), first)
    done = _as_goal(first.bodies[0], "completed")
    text = _run_main(monkeypatch, capsys, [done], _pr_record(), _CapturingRT(),
                     output="human")
    line = next(ln for ln in text.splitlines()
                if ln.startswith("  [investigate_suppressed]"))
    assert FLAGGED in line and "#539" in line
    assert HEAD[:10] in line and "g-115-9001" in line and "not re-filed" in line
