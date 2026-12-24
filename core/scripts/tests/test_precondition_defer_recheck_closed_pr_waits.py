"""Tests for the stored PR waits on a closed PR, and the PR reader the sweep shares with the release provider ().

A stored pr_merged or pr_ready wait on a PR closed without merge can never pass, and the selector withholds the goal for
good. What these tests pin:
  - such a wait gets one Unblock goal and one note; an OPEN or MERGED PR gets neither, and nothing is ever cleared;
  - a second pass files and notes nothing, an open Unblock is reused, and dry-run writes nothing;
  - PR states are read behind two controls (a nonexistent PR unreadable, an open PR reading OPEN); a failing gh, a gh that
    invents states, or a stale cached answer reads as unknown, never as merged or closed;
  - with no open PR in any waited repo, a state counts only in a repo where gh just read a listed PR in that same state
    right; a misread, unreadable or unlisted one still leaves it unknown;
  - the release provider gets the same reader and each goal's own stored-check result.

Hermetic: gh is a fake subprocess.run, _rt is monkeypatched, the PR cache is off, the world is a tmp dir.

Run: STORAGE_BACKEND=local python3 -m pytest core/scripts/tests/test_precondition_defer_recheck_closed_pr_waits.py -q
"""
import hashlib
import importlib.util
import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import _rt  # noqa: E402
import predicate  # noqa: E402

_spec = importlib.util.spec_from_file_location("precondition_defer_recheck_g13728", SCRIPT_DIR / "precondition-defer-recheck.py")
SWEEP = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(SWEEP)

HEADER = "X-Mind-Expect-Field-Sha256"
REPO = "acme/widget"


class FakeGh:
    """subprocess.run for predicate.py's two gh reads. states maps "owner/name#n" to a state; a PR it lacks does not
    exist. open_prs lists an open PR per repo. fail makes every call exit 1; invent answers every view with that state.
    misread maps a PR to the wrong state its view answers (None: unreadable); unlisted names repos whose list exits 1."""

    def __init__(self, states=None, open_prs=None, fail=False, invent=None, misread=None, unlisted=()):
        self.states, self.open_prs, self.fail, self.invent = states or {}, open_prs, fail, invent
        self.misread, self.unlisted = misread or {}, unlisted
        self.calls = []

    def run(self, cmd, **kw):
        self.calls.append(list(cmd))
        assert cmd[:2] == ["gh", "pr"], cmd
        repo = cmd[cmd.index("--repo") + 1]
        if self.fail or (cmd[2] == "list" and repo in self.unlisted):
            return subprocess.CompletedProcess(cmd, 1, "", "gh: connection refused")
        if cmd[2] == "list":
            asked = cmd[cmd.index("--state") + 1]
            if asked == "closed":  # gh lists the merged ones under "closed" too, unless the search leaves them out
                assert cmd[cmd.index("--search") + 1] == "is:unmerged", cmd
            numbers = self.open_prs if self.open_prs is not None and asked == "open" else [
                int(k.split("#")[1]) for k, v in self.states.items() if k.startswith(repo + "#") and v == asked.upper()]
            return subprocess.CompletedProcess(cmd, 0, json.dumps([{"number": n} for n in numbers[:1]]), "")
        key = "%s#%s" % (repo, cmd[3])
        state = self.invent or self.misread.get(key, self.states.get(key))
        if state is None:
            return subprocess.CompletedProcess(cmd, 1, "", "GraphQL: Could not resolve to a PullRequest")
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"state": state}), "")


class Daemon:
    """The daemon calls the sweep makes: the goal read, note writes (compare-and-swap) and add-goal."""

    def __init__(self, goals, refuse_add=False):
        self.goals, self.notes, self.added, self.clears, self.refuse_add = goals, [], [], [], refuse_add

    def read(self, source="world", active=False, **kw):
        return json.dumps({"aspirations": [{"id": "asp-9", "goals": self.goals}] if source == "world" else []})

    def add(self, asp_id, record, source="world", overrides=None):
        if self.refuse_add:
            raise _rt.RtError("refused", status=409, body='{"error":"duplicate"}')
        gid = "g-9-%d" % (90 + len(self.added))
        self.added.append((asp_id, record, source))
        self.goals.append({"id": gid, "status": "pending", "origin_signal": record["origin_signal"], "verification": {}})
        return {"goal_id": gid}

    def rt_call(self, method, path, query=None, body=None, headers=None):
        assert (method, path) == ("POST", "/v1/aspirations/update-goal"), (method, path)
        assert query["field"] != "defer_reason", "the closed-PR lane never clears"
        self.notes.append((query["id"], json.loads(body)))
        for g in self.goals:
            if g["id"] == query["id"]:
                assert headers[HEADER] == hashlib.sha256((g.get("progress_note") or "").encode("utf-8")).hexdigest()
                g["progress_note"] = json.loads(body)
        return json.dumps({"ok": True, "precondition": {"checked": True, "sha256": headers[HEADER]}})

    def update_goal(self, goal_id, field, value, source="world"):
        self.clears.append((goal_id, field))
        return {"ok": True}


def wait(pr, type_="pr_merged", **over):
    return dict({"id": "pc-pr-%d" % pr, "type": type_, "repo": REPO, "pr": pr}, **over)


def goal(gid, *pcs, **over):
    g = {"id": gid, "title": "Ship the widget exporter", "status": "pending", "priority": "HIGH", "category": "infra",
         "progress_note": "", "verification": {"preconditions": list(pcs)}}
    g.update(over)
    return g


@pytest.fixture(autouse=True)
def no_pr_cache(monkeypatch):
    monkeypatch.setenv("MIND_GOAL_SELECTOR_PROBE", "1")  # predicate.py's caches off: every read asks the fake


def run(monkeypatch, capsys, tmp_path, goals, gh, apply=True, refuse_add=False, extra=()):
    daemon = Daemon(goals, refuse_add=refuse_add)
    monkeypatch.setattr(predicate.subprocess, "run", gh.run)
    monkeypatch.setattr(SWEEP, "WORLD_DIR", str(tmp_path))
    monkeypatch.setattr(_rt, "aspirations_read", daemon.read)
    monkeypatch.setattr(_rt, "aspirations_add_goal", daemon.add)
    monkeypatch.setattr(_rt, "aspirations_update_goal", daemon.update_goal)
    monkeypatch.setattr(_rt, "rt_call", daemon.rt_call)
    argv = ["precondition-defer-recheck.py", "--metrics-log", str(tmp_path / "m.jsonl")] + list(extra)
    monkeypatch.setattr(sys, "argv", argv + (["--apply"] if apply else []))
    assert SWEEP.main() == 0
    out = capsys.readouterr()
    return json.loads(out.out), daemon, out.err


OPEN_ELSEWHERE = {REPO + "#1": "OPEN"}


def test_a_stored_wait_on_a_closed_pr_gets_one_unblock_and_one_note(monkeypatch, capsys, tmp_path):
    gh = FakeGh(dict(OPEN_ELSEWHERE, **{REPO + "#7": "CLOSED"}))
    result, daemon, _ = run(monkeypatch, capsys, tmp_path, [goal("g-9-1", wait(7))], gh)
    lane = result["closed_pr_waits"]
    assert lane["closed"] == [{"goal_id": "g-9-1", "source": "world", "prs": [REPO + "#7"]}]
    assert lane["filed"] == ["g-9-90"] and lane["noted"] == ["g-9-1"] and lane["failed"] == []
    (asp_id, record, source), = daemon.added
    assert (asp_id, source) == ("asp-9", "world")
    assert record["origin_signal"] == "unblock:g-9-1" and record["priority"] == "HIGH"
    assert REPO + "#7" in record["description"] and "g-9-1" not in record["title"]
    (noted, text), = daemon.notes
    assert noted == "g-9-1" and "CLOSED without merge" in text and "g-9-90" in text
    assert daemon.clears == []
    assert result["pr_controls"]["passed"] is True


@pytest.mark.parametrize("state", ["OPEN", "MERGED"])
def test_an_open_or_merged_pr_gets_no_signal(monkeypatch, capsys, tmp_path, state):
    gh = FakeGh(dict(OPEN_ELSEWHERE, **{REPO + "#7": state}))
    result, daemon, _ = run(monkeypatch, capsys, tmp_path, [goal("g-9-1", wait(7))], gh)
    lane = result["closed_pr_waits"]
    assert lane["waiting_goals"] == 1 and lane["closed"] == [] and lane["unknown"] == []
    assert daemon.added == [] and daemon.notes == []


def test_a_pr_ready_wait_counts_and_a_woken_wait_does_not(monkeypatch, capsys, tmp_path):
    gh = FakeGh(dict(OPEN_ELSEWHERE, **{REPO + "#7": "CLOSED", REPO + "#8": "CLOSED"}))
    woken = wait(8, anchor="2026-01-01T00:00:00", delay_seconds=0)
    result, daemon, _ = run(monkeypatch, capsys, tmp_path,
                            [goal("g-9-1", wait(7, "pr_ready")), goal("g-9-2", woken)], gh)
    assert [c["goal_id"] for c in result["closed_pr_waits"]["closed"]] == ["g-9-1"]


def test_a_second_pass_files_and_notes_nothing(monkeypatch, capsys, tmp_path):
    gh = FakeGh(dict(OPEN_ELSEWHERE, **{REPO + "#7": "CLOSED"}))
    goals = [goal("g-9-1", wait(7))]
    run(monkeypatch, capsys, tmp_path, goals, gh)
    result, daemon, _ = run(monkeypatch, capsys, tmp_path, goals, gh)
    assert result["closed_pr_waits"]["already"] == ["g-9-1"]
    assert daemon.added == [] and daemon.notes == []


def test_an_open_unblock_is_reused_not_filed_twice(monkeypatch, capsys, tmp_path):
    gh = FakeGh(dict(OPEN_ELSEWHERE, **{REPO + "#7": "CLOSED"}))
    other = {"id": "g-9-50", "status": "pending", "origin_signal": "unblock:g-9-1", "verification": {}}
    result, daemon, _ = run(monkeypatch, capsys, tmp_path, [goal("g-9-1", wait(7)), other], gh)
    assert daemon.added == []
    (noted, text), = daemon.notes
    assert noted == "g-9-1" and "g-9-50 is this goal's open Unblock" in text


def test_a_refused_filing_writes_no_note_so_the_next_pass_tries_again(monkeypatch, capsys, tmp_path):
    gh = FakeGh(dict(OPEN_ELSEWHERE, **{REPO + "#7": "CLOSED"}))
    result, daemon, err = run(monkeypatch, capsys, tmp_path, [goal("g-9-1", wait(7))], gh, refuse_add=True)
    assert [f["goal_id"] for f in result["closed_pr_waits"]["failed"]] == ["g-9-1"]
    assert daemon.notes == [] and "no Unblock filed for g-9-1" in err


def test_a_goal_whose_note_field_is_full_still_gets_its_unblock(monkeypatch, capsys, tmp_path):
    gh = FakeGh(dict(OPEN_ELSEWHERE, **{REPO + "#7": "CLOSED"}))
    full = goal("g-9-1", wait(7), progress_note="x" * 70000)
    result, daemon, _ = run(monkeypatch, capsys, tmp_path, [full], gh)
    lane = result["closed_pr_waits"]
    assert lane["filed"] == ["g-9-90"] and daemon.notes == []
    assert [f["goal_id"] for f in lane["failed"]] == ["g-9-1"] and "rotation" in lane["failed"][0]["why"]


def test_dry_run_writes_nothing_and_names_what_it_would_do(monkeypatch, capsys, tmp_path):
    gh = FakeGh(dict(OPEN_ELSEWHERE, **{REPO + "#7": "CLOSED"}))
    result, daemon, _ = run(monkeypatch, capsys, tmp_path, [goal("g-9-1", wait(7))], gh, apply=False)
    assert result["closed_pr_waits"]["would_file"] == ["g-9-1"] and result["closed_pr_waits"]["would_note"] == ["g-9-1"]
    assert daemon.added == [] and daemon.notes == []


def test_a_single_goal_run_still_sees_an_open_unblock_elsewhere(monkeypatch, capsys, tmp_path):
    gh = FakeGh(dict(OPEN_ELSEWHERE, **{REPO + "#7": "CLOSED"}))
    other = {"id": "g-9-50", "status": "pending", "origin_signal": "unblock:g-9-1", "verification": {}}
    result, daemon, _ = run(monkeypatch, capsys, tmp_path, [goal("g-9-1", wait(7)), other], gh,
                            extra=["--goal", "g-9-1", "--source", "world"])
    assert daemon.added == [] and len(daemon.notes) == 1


# --- the reader and its two controls ----------------------------------------------------------------------------------

def test_a_failing_gh_reads_as_unknown_never_as_merged_or_closed(monkeypatch, capsys, tmp_path):
    result, daemon, err = run(monkeypatch, capsys, tmp_path, [goal("g-9-1", wait(7))], FakeGh(fail=True))
    lane = result["closed_pr_waits"]
    assert lane["unknown"] == [{"goal_id": "g-9-1", "pr": REPO + "#7"}] and lane["closed"] == []
    assert daemon.added == [] and daemon.notes == []
    assert result["pr_controls"]["passed"] is False and "every PR state is unknown" in err


@pytest.mark.parametrize("gh, why", [
    (FakeGh(invent="MERGED"), "nonexistent-PR control read MERGED"),
    (FakeGh(invent="CLOSED"), "nonexistent-PR control read CLOSED"),
    (FakeGh({REPO + "#1": "MERGED", REPO + "#7": "CLOSED"}, open_prs=[1]), "open-PR control read MERGED"),
    (FakeGh({REPO + "#7": "CLOSED"}, misread={REPO + "#7": "MERGED"}), "#7 is listed CLOSED but read MERGED"),
    (FakeGh({REPO + "#6": "MERGED", REPO + "#7": "CLOSED"}, misread={REPO + "#6": "CLOSED"}),
     "#6 is listed MERGED but read CLOSED"),
    (FakeGh({REPO + "#6": "MERGED", REPO + "#7": "CLOSED"}, misread={REPO + "#6": None}), "could not be checked"),
    (FakeGh({REPO + "#7": "CLOSED"}, unlisted=[REPO]), "could not be listed"),
    (FakeGh(misread={REPO + "#7": "CLOSED"}), "it lists no PR"),
])
def test_a_failed_control_makes_every_state_unknown(monkeypatch, capsys, tmp_path, gh, why):
    result, daemon, _ = run(monkeypatch, capsys, tmp_path, [goal("g-9-1", wait(7))], gh)
    assert why in result["pr_controls"]["detail"]
    assert result["closed_pr_waits"]["closed"] == [] and daemon.added == []


def test_a_closed_pr_is_seen_when_no_waited_repo_has_an_open_one(monkeypatch, capsys, tmp_path):
    gh = FakeGh({REPO + "#6": "MERGED", REPO + "#7": "CLOSED"})
    result, daemon, _ = run(monkeypatch, capsys, tmp_path, [goal("g-9-1", wait(7))], gh)
    assert result["pr_controls"]["passed"] is True and "no open PR found" in result["pr_controls"]["detail"]
    assert result["closed_pr_waits"]["filed"] == ["g-9-90"] and result["closed_pr_waits"]["noted"] == ["g-9-1"]
    assert daemon.clears == []


def pr_states(monkeypatch, gh, *repos):
    monkeypatch.setattr(predicate.subprocess, "run", gh.run)
    return SWEEP.PrStates(repos)


def test_a_merged_pr_is_seen_when_no_waited_repo_has_an_open_one(monkeypatch):
    assert pr_states(monkeypatch, FakeGh({REPO + "#6": "MERGED"}), REPO).state(REPO, 6) == "MERGED"


def test_without_an_open_pr_only_a_state_read_right_in_that_repo_counts(monkeypatch):
    # acme/widget lists merged PRs and no closed one, so its CLOSED reading of #5 has nothing behind it, whatever
    # acme/other showed; acme/dark cannot be listed at all.
    gh = FakeGh({REPO + "#6": "MERGED", REPO + "#5": "MERGED", "acme/other#3": "CLOSED", "acme/dark#2": "MERGED"},
                misread={REPO + "#5": "CLOSED"}, unlisted=["acme/dark"])
    states = pr_states(monkeypatch, gh, REPO, "acme/other", "acme/dark")
    assert states.state(REPO, 6) == "MERGED"
    assert states.state(REPO, 5) is None
    assert states.state("acme/other", 3) == "CLOSED"
    assert states.state("acme/dark", 2) is None


def test_the_open_control_looks_at_the_other_waited_repos(monkeypatch, capsys, tmp_path):
    gh = FakeGh({REPO + "#7": "CLOSED", "acme/other#3": "OPEN"})
    goals = [goal("g-9-1", wait(7)), goal("g-9-2", dict(wait(3), repo="acme/other"))]
    result, _, _ = run(monkeypatch, capsys, tmp_path, goals, gh)
    assert result["pr_controls"]["passed"] is True
    assert [c["goal_id"] for c in result["closed_pr_waits"]["closed"]] == ["g-9-1"]


def test_a_stale_cached_state_is_unknown_to_the_sweep(monkeypatch, tmp_path):
    cache = tmp_path / "pr-cache.json"
    cache.write_text(json.dumps({REPO + "#7": {"state": "CLOSED", "checked_at": "2020-01-01T00:00:00"}}))
    monkeypatch.delenv("MIND_GOAL_SELECTOR_PROBE")
    monkeypatch.setattr(predicate, "_pr_cache_path", lambda: cache)
    gh = FakeGh({REPO + "#1": "OPEN"})
    monkeypatch.setattr(predicate.subprocess, "run", gh.run)
    states = SWEEP.PrStates()
    assert states.state(REPO, 7) is None  # the probe of #7 fails; predicate would answer CLOSED from the old entry
    assert states.state(REPO, 1) == "OPEN"


# --- the reader reaches the release provider --------------------------------------------------------------------------

STUB = '''
import json
from pathlib import Path


def release_verdicts(goals, context):
    seen = {"checks": context["checks"], "state": context["pr_state"]("acme/widget", 5)}
    (Path(__file__).resolve().parent / "seen.json").write_text(json.dumps(seen))
    return []
'''


def test_the_provider_gets_the_reader_and_each_goals_check_result(monkeypatch, capsys, tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "defer_release_provider.py").write_text(STUB)
    old = (datetime.now() - timedelta(hours=5)).isoformat(timespec="seconds")
    defer = {"defer_reason": "precondition_unmet: waits on a PR", "defer_reason_set_at": old}
    goals = [goal("g-9-1", **defer), goal("g-9-2", wait(5), **defer),
             goal("g-9-3", {"type": "not_machine_checkable", "id": "pc-n"}, **defer), goal("g-9-4", "a string gate", **defer)]
    gh = FakeGh({REPO + "#5": "OPEN", REPO + "#1": "OPEN"}, open_prs=[1])
    run(monkeypatch, capsys, tmp_path, goals, gh)
    seen = json.loads((tmp_path / "scripts" / "seen.json").read_text())
    assert seen["state"] == "OPEN"
    assert seen["checks"] == {"g-9-1": "none", "g-9-2": "fail", "g-9-3": "unverifiable", "g-9-4": "unverifiable"}
