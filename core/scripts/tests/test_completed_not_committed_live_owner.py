"""A stranded pull request that a live goal of another origin already names is not re-filed ().

The stranded-unmerged lane deduplicated only against its OWN Investigates: an open one, or a completed one
holding the head's lease. It filed a HIGH "merge it" Investigate for a pull request that another live goal
(a Land goal, a CI-red Unblock, a land-or-retire goal) already owned, and a Body spent a work unit finding
that out. These tests pin the owner check: which texts name a pull request, which goals count as owners,
that the hold ends when the owner does, and that main() reports the skip in investigate_suppressed.

They drive main() with every impure collaborator stubbed, the way
test_completed_not_committed_filing_report.py does.
"""

from __future__ import annotations

import datetime
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_spec = importlib.util.spec_from_file_location(
    "cnc_live_owner", CORE_SCRIPTS / "completed-not-committed-sweep.py")
cnc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cnc)


@pytest.fixture(autouse=True)
def _no_history_purge_state(monkeypatch):
    """main() scans nothing while a history purge is pending on the checkout it runs from, as a
    long-lived clone can be (g-378-19797). test_purge_twin.py covers that behaviour."""
    monkeypatch.setattr(cnc, "_purge_twin", None)


HEAD = "6b0d7b6e04d239c843e0f4576f2909cd2f1efa3e"
GOAL_SHA = "7896aa5470fd203e07798ac373b45448063ee75d"
FLAGGED = "g-363-244"
OWNER = "g-391-154"
ORG = "acme-org"


def _url(repo, number):
    return f"https://forge.example.invalid/{ORG}/{repo}/pull/{number}"


def _owner(description="", title="", gid=OWNER, status="pending", **extra):
    return dict({"id": gid, "status": status, "title": title, "description": description}, **extra)


class _RT:
    def __init__(self):
        self.bodies = []

    def aspirations_add_goal(self, asp_id, body, source=None):
        self.bodies.append(body)
        return {"id": "g-115-9999"}


def _run_main(monkeypatch, capsys, queue, repo, number, others=(), output="json", pr_title="the change"):
    """Drive main() over one completed goal whose commit sits on PR `number` of `repo`."""
    now = datetime.datetime.now()
    fmt = lambda hours: (now - datetime.timedelta(hours=hours)).isoformat(timespec="seconds")
    goal = {"id": FLAGGED, "_source": "world", "_aspiration_id": "asp-363", "status": "completed",
            "completed_at": fmt(48), "title": "a change that never reached main",
            "verification": {"outcomes": [f"commit {GOAL_SHA}"]}}
    pr = {"state": "OPEN", "number": number, "url": _url(repo, number), "title": pr_title,
          "created_at": fmt(40), "merge_commit_sha": None, "draft": False, "body": "", "head_sha": HEAD}
    rt = _RT()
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
    monkeypatch.setattr(cnc, "build_default_status", lambda shas, repos, refs: {s: False for s in shas})
    monkeypatch.setattr(cnc, "build_pr_status", lambda shas, repos: {s: dict(pr) for s in shas})
    monkeypatch.setattr(cnc, "build_deploy_hold_status", lambda *a, **k: {})
    monkeypatch.setattr(cnc, "build_backport_status", lambda *a, **k: {})
    monkeypatch.setattr(cnc, "build_landed_elsewhere_status", lambda *a, **k: {})
    if others:
        real = cnc.classify_stranded

        def with_others(*args, **kwargs):
            entry = real(*args, **kwargs)
            if entry is not None:
                entry["other_pull_requests"] = list(others)
            return entry

        monkeypatch.setattr(cnc, "classify_stranded", with_others)
    monkeypatch.setattr(cnc, "_rt", rt)
    monkeypatch.setattr(sys, "argv", ["completed-not-committed-sweep.py", "--apply", "--no-fetch",
                                      "--output", output])
    assert cnc.main() == 0
    out = capsys.readouterr().out
    return (json.loads(out) if output == "json" else out), rt


# The three shapes the originating report measured: a Land goal naming the URL, a CI-red Unblock and a
# land-or-retire goal naming the repo beside the number.
CASES = [
    ("acme-collect-service", 113, _owner(title="Land: the collect change in its turn",
                                        description=f"Land {_url('acme-collect-service', 113)} in its turn.")),
    ("Acme-Widget-Server", 1353, _owner(title="Unblock: CI red on Widget-Server PR 1353")),
    ("Acme-Widget-Server", 1344, _owner(title="Land or retire Acme-Widget-Server PR 1344")),
]


@pytest.mark.parametrize("repo,number,owner", CASES, ids=["land-url", "ci-red", "land-or-retire"])
def test_a_live_owner_goal_is_not_re_filed(monkeypatch, capsys, repo, number, owner):
    report, rt = _run_main(monkeypatch, capsys, [owner], repo, number)
    assert report["stranded_count"] == 1
    assert rt.bodies == [] and report["investigate_created"] == []
    [row] = report["investigate_suppressed"]
    assert row["reason"] == f"live_owner_goal:{OWNER}"
    assert row["owner_goals"] == [OWNER]
    assert row["pull_request"] == number


@pytest.mark.parametrize("status", ["completed", "skipped", "expired", "decomposed", "superseded"])
def test_the_hold_ends_when_the_owner_goal_does(monkeypatch, capsys, status):
    repo, number, owner = CASES[0]
    report, rt = _run_main(monkeypatch, capsys, [dict(owner, status=status)], repo, number)
    assert report["investigate_suppressed"] == []
    assert report["investigate_created"] == ["g-115-9999"]


@pytest.mark.parametrize("status", ["pending", "in-progress", "blocked", "candidate"])
def test_every_non_terminal_status_holds(monkeypatch, capsys, status):
    repo, number, owner = CASES[0]
    report, _ = _run_main(monkeypatch, capsys, [dict(owner, status=status)], repo, number)
    assert [r["reason"] for r in report["investigate_suppressed"]] == [f"live_owner_goal:{OWNER}"]


def test_a_title_leading_with_the_owner_id_holds_through_main(monkeypatch, capsys):
    repo, number, _ = CASES[0]
    owner = _owner(title="land it", description="the pull request is named only in its progress note")
    report, rt = _run_main(monkeypatch, capsys, [owner], repo, number, pr_title=f"{OWNER}: the change")
    assert rt.bodies == []
    assert [r["reason"] for r in report["investigate_suppressed"]] == [f"live_owner_goal:{OWNER}"]


def test_the_human_report_names_the_owner(monkeypatch, capsys):
    repo, number, owner = CASES[0]
    text, _ = _run_main(monkeypatch, capsys, [owner], repo, number, output="human")
    assert f"[investigate_suppressed] {FLAGGED}: PR #{number}" in text
    assert f"live goal(s) {OWNER} already name" in text


@pytest.mark.parametrize("owner", [
    _owner(description=_url("acme-collect-service", 1130)),
    _owner(description=_url("acme-collect-service-v2", 113)),
    _owner(description="see acme-collect-service PR 1137"),
    _owner(description=_url("acme-collect-service", 113), recurring=True),
    _owner(description=_url("acme-collect-service", 113),
           origin_signal="investigate:stranded-unmerged-g-001-77"),
    _owner(description=_url("acme-collect-service", 113),
           origin_signal="investigate:completed-not-committed-g-001-77"),
    _owner(description="PR 113 of another-repo"),
], ids=["longer-number", "other-repo", "longer-number-name", "recurring", "stranded-own", "unpushed-own",
        "number-of-other-repo"])
def test_these_do_not_own_the_pull_request(monkeypatch, capsys, owner):
    report, _ = _run_main(monkeypatch, capsys, [owner], "acme-collect-service", 113)
    assert report["investigate_suppressed"] == []
    assert report["investigate_created"] == ["g-115-9999"]


@pytest.mark.parametrize("text", [
    "merge acme-collect-service PR 113 in its turn",
    "acme-collect-service PR #113",
    "see acme-collect-service#113",
    "Acme-Collect-Service (PR 113)",
    "PR 113 of acme-collect-service",
    "pull request 113 in acme-collect-service",
    "acme-collect-service's PR 113",
])
def test_these_name_the_pull_request(text):
    pr = {"url": _url("acme-collect-service", 113), "number": 113}
    assert cnc._live_owner_goal(pr, [_owner(description=text)], set()) == OWNER


def test_a_short_name_two_checkouts_share_names_nothing():
    pr = {"url": _url("Acme-Widget-Server", 7), "number": 7}
    goals = [_owner(description="Widget-Server PR 7")]
    assert cnc._live_owner_goal(pr, goals, {"Acme-Widget-Server"}) == OWNER
    assert cnc._live_owner_goal(pr, goals, {"Acme-Widget-Server", "Other-Widget-Server"}) is None
    # the full name stays unambiguous
    full = [_owner(description="Acme-Widget-Server PR 7")]
    assert cnc._live_owner_goal(pr, full, {"Acme-Widget-Server", "Other-Widget-Server"}) == OWNER


def test_a_short_name_inside_a_longer_name_names_nothing():
    pr = {"url": _url("Acme-Widget-Server", 7), "number": 7}
    assert cnc._live_owner_goal(pr, [_owner(description="Other-Widget-Server PR 7")], set()) is None


@pytest.mark.parametrize("url", [None, "", "https://forge.example.invalid/pull/539"])
def test_a_url_without_owner_and_repo_names_nothing(url):
    assert cnc._live_owner_goal({"url": url, "number": 539}, [_owner(description="pull/539")], set()) is None


def test_another_open_pull_request_of_the_entry_still_files(monkeypatch, capsys):
    repo, number, owner = CASES[0]
    other = {"number": 140, "state": "OPEN", "url": _url(repo, 140)}
    report, _ = _run_main(monkeypatch, capsys, [owner], repo, number, others=[other])
    assert report["investigate_suppressed"] == []
    assert report["investigate_created"] == ["g-115-9999"]


def test_every_open_pull_request_owned_is_not_filed(monkeypatch, capsys):
    repo, number, owner = CASES[0]
    other = {"number": 140, "state": "OPEN", "url": _url(repo, 140)}
    closed = {"number": 141, "state": "CLOSED", "url": _url(repo, 141)}
    second = _owner(title=f"Land {repo} PR 140", gid="g-391-155")
    report, _ = _run_main(monkeypatch, capsys, [owner, second], repo, number, others=[other, closed])
    [row] = report["investigate_suppressed"]
    assert row["owner_goals"] == [OWNER, "g-391-155"]
    assert row["reason"] == f"live_owner_goal:{OWNER},g-391-155"
    assert report["investigate_created"] == []


@pytest.mark.parametrize("title,gid", [
    (f"{OWNER}: land the collect change", OWNER),
    (f"[{OWNER}] land the collect change", OWNER),
    ("g-370-12419-a: build the departure", "g-370-12419-a"),
], ids=["colon", "bracket", "lettered-unit"])
def test_a_goal_whose_id_leads_the_pr_title_owns_it(title, gid):
    pr = {"url": _url("acme-collect-service", 113), "number": 113, "title": title}
    assert cnc._live_owner_goal(pr, [_owner(gid=gid)], set()) == gid


@pytest.mark.parametrize("title,owner", [
    ("g-370-12419-a: build the departure", _owner(gid="g-370-12419")),
    (f"land the change ({OWNER})", _owner()),
    (f"{OWNER}: land the change", _owner(status="completed")),
    (f"{OWNER}: land the change", _owner(recurring=True)),
    ("land the change", _owner(gid=None)),
], ids=["parent-of-lettered", "id-not-leading", "owner-done", "owner-recurring", "no-id-anywhere"])
def test_a_pr_title_names_no_other_owner(title, owner):
    pr = {"url": _url("acme-collect-service", 113), "number": 113, "title": title}
    assert cnc._live_owner_goal(pr, [owner], set()) is None
