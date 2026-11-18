"""claim-quiet-report: the read-only quiet-time report (claim take-back change 3,
step one, 2026-11-17).

Each counting rule has a positive and a negative control: what counts as a
progress signal (a commit naming the goal as a whole token; a post the stranded-
claim sweep would count, never a claim or release post), where a completed hold
starts (the holder's LAST claim post before the close, never the record's
`started`, which survives a release and re-claim), and the exit code when a
source cannot be read. The post matcher and the board read are imported from
stranded-claim-sweep.py, so a change there selects this file in the scoped tier.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "claim-quiet-report.py"
_SPEC = importlib.util.spec_from_file_location("claim_quiet_report_ut", SCRIPT)
cqr = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(cqr)

NOW = dt.datetime(2026, 11, 17, 12, 0, 0)
G = "g-900-01"


def ago(hours):
    return NOW - dt.timedelta(hours=hours)


def post(kind, hours_ago, tags=(), text="", author="alpha"):
    return {"type": kind, "timestamp": ago(hours_ago).isoformat(), "tags": list(tags),
            "text": text, "author": author, "id": f"msg-{kind}-{hours_ago}"}


def test_parse_git_log_reads_author_time_and_whole_token_ids():
    t = int(dt.datetime(2026, 11, 17, 10, 0, tzinfo=dt.timezone.utc).timestamp())
    raw = (f"\x1eaaa\x1f{t}\x1ffix: thing ({G})\n\nsee {G}-holder and xg-900-7\n"
           f"\x1ebbb\x1f{t}\x1fchore: no goal named here\n"
           f"\x1eccc\x1f{t}\x1fwork on g-900-012\n"
           f"\x1eddd\x1f{t}\x1ffeat(g-900-02): other work\n\nfollows {G}\n"
           f"\x1eeee\x1f{t}\x1fdocs: a subject naming no goal\n\nfor {G}\n")
    when = dt.datetime(2026, 11, 17, 10, 0)
    assert cqr.parse_git_log(raw) == {"aaa": (when, frozenset({G})),
                                      "ccc": (when, frozenset({"g-900-012"})),
                                      "ddd": (when, frozenset({"g-900-02"})),
                                      "eee": (when, frozenset({G}))}


def test_post_signals_count_what_the_sweep_counts_and_skip_claims_and_releases():
    posts = [
        post("claim", 9, tags=[G]),                                # who holds it
        post("release", 8, tags=[G]),                              # who let it go
        post("status", 7, tags=[G]),                               # exact tag
        post("finding", 6, tags=[f"target:{G}"]),                  # <word>:<id> tag
        post("status", 5, text=f"still working {G} today"),        # bare text mention
        post("status", 4, text=f"PR 413 ({G}) is green"),          # next to a PR ref
        post("status", 3, tags=[f"requires_action_by:{G}-holder"]),  # only contains it
    ]
    assert cqr.post_signals(G, posts) == [
        (ago(7), "post:status"), (ago(6), "post:finding"), (ago(4), "post:status")]


def test_claim_post_times_keep_exact_tags_and_the_given_holder():
    posts = [post("claim", 30, tags=[G], author="alpha"),
             post("claim", 20, tags=[G], author="echo"),
             post("claim", 10, tags=[f"target:{G}"], author="alpha"),
             post("status", 5, tags=[G], author="alpha")]
    assert cqr.claim_post_times(G, posts, "alpha") == [ago(30)]
    assert cqr.claim_post_times(G, posts, None) == [ago(30), ago(20)]


def test_quiet_profile_measures_every_stretch_inside_the_hold():
    prof = cqr.quiet_profile(ago(6), ago(0), [ago(7), ago(5), ago(1), ago(-1)])
    assert prof == {"hold_h": 6.0, "signals": 2, "first_quiet_h": 1.0,
                    "last_quiet_h": 1.0, "max_quiet_h": 4.0}
    bare = cqr.quiet_profile(ago(3), ago(0), [])
    assert (bare["signals"], bare["first_quiet_h"], bare["max_quiet_h"]) == (0, 3.0, 3.0)


def test_percentile_is_nearest_rank():
    vals = [float(v) for v in range(1, 11)]
    assert [cqr.percentile(vals, q) for q in (50, 90, 95)] == [5.0, 9.0, 10.0]
    assert cqr.percentile([], 90) is None


def test_history_starts_at_the_holders_last_claim_post_before_the_close():
    completed = [
        {"id": G, "completed_at": ago(2).isoformat(), "completed_by": "alpha",
         "started": ago(500).isoformat()},
        {"id": "g-900-02", "completed_at": ago(3).isoformat(), "completed_by": "alpha",
         "started": ago(4).isoformat()},
        {"id": "g-900-03", "completed_at": ago(3).isoformat(), "recurring": True},
    ]
    posts = [post("claim", 50, tags=[G]), post("release", 40, tags=[G]),
             post("claim", 10, tags=[G]), post("status", 5, tags=[G]),
             post("claim", 1, tags=[G])]
    hist = cqr.build_report([], completed, posts, [], [], NOW)["history"]
    assert hist["holds"] == 1
    row = hist["rows"][0]
    assert row["claimed_at"] == ago(10).isoformat()
    assert (row["hold_h"], row["signals"], row["max_quiet_h"]) == (8.0, 1, 5.0)
    assert hist["left_out"] == {"recurring": 1, "no_close_time": 0,
                                "no_claim_post_by_holder": 1}


def test_now_rows_sort_quietest_first_and_thresholds_count_nonrecurring_claims():
    in_progress = [
        {"id": "g-900-10", "claimed_by": "alpha", "claimed_by_sid": "abcdef12",
         "claimed_at": ago(12).isoformat()},
        {"id": "g-900-11", "claimed_by": "echo", "claimed_by_sid": "12345678",
         "claimed_at": ago(3).isoformat()},
        {"id": "g-900-12", "claimed_by": "zeta", "claimed_by_sid": "99999999",
         "claimed_at": ago(40).isoformat(), "recurring": True},
    ]
    commits = [(ago(2), frozenset({"g-900-11"})), (ago(20), frozenset({"g-900-10"}))]
    completed = [{"id": "g-900-20", "completed_at": ago(1).isoformat(),
                  "completed_by": "alpha"}]
    rep = cqr.build_report(in_progress, completed, [post("claim", 7, tags=["g-900-20"])],
                           commits, [], NOW)
    assert [(r["goal"], r["quiet_h"], r["signals"]) for r in rep["now"]] == [
        ("g-900-12", 40.0, 0), ("g-900-10", 12.0, 0), ("g-900-11", 2.0, 1)]
    assert [(t["point"], t["hours"], t["now_claims_quieter"], t["now_claims"])
            for t in rep["thresholds"]] == [
        ("p90", 6.0, 1, 2), ("p95", 6.0, 1, 2), ("max", 6.0, 1, 2)]


def test_log_rows_count_from_the_holders_own_log_and_skip_picking_the_goal():
    def row(kind, hours_ago, content="work"):
        return {"goal_id": G, "entry_type": kind, "timestamp": ago(hours_ago).isoformat(),
                "content": content}
    logs = [("alpha", row("observation", 9, cqr.sweep.CLAIM_BREADCRUMB_MARKER + ": claimed")),
            ("alpha", row("scorer_override", 8)),
            ("alpha", row("finding", 4)),
            ("bravo", row("finding", 2, "a mention in another agent's log"))]
    in_progress = [{"id": G, "claimed_by": "alpha", "claimed_by_sid": "abc123",
                    "claimed_at": ago(10).isoformat()}]
    r = cqr.build_report(in_progress, [], [], [], logs, NOW)["now"][0]
    assert (r["signals"], r["last_signal"], r["quiet_h"], r["longest_quiet_h"]) == (
        1, "log:finding", 4.0, 6.0)


def test_goal_query_is_a_get_and_refuses_an_empty_reply(monkeypatch):
    calls = []

    def fake(method, path, query=None, body=None, headers=None):
        calls.append((method, path, dict(query or {})))
        return ""

    monkeypatch.setattr(cqr._rt, "rt_call", fake)
    rows, why = cqr._query_goals("completed")
    assert rows is None and "returned nothing" in why
    assert calls == [("GET", "/v1/aspirations/query",
                      {"goal_status": "completed", "full": "true"})]


def test_read_commits_reads_the_repo_and_reports_a_failed_log(tmp_path):
    repo = tmp_path / "r"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t",
                    "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                    "-c", "core.hooksPath=/dev/null", "commit", "-q", "--allow-empty",
                    "-m", f"work ({G})"], check=True)
    rows, why = cqr.read_commits(repo, 1)
    assert why is None and [ids for _, ids in rows.values()] == [frozenset({G})]
    rows, why = cqr.read_commits(tmp_path / "missing", 1)
    assert rows == {} and why and "missing" in why


def test_main_counts_a_commit_once_when_two_repos_carry_it(monkeypatch, capsys):
    one = {"aaa": (ago(1), frozenset({G}))}
    monkeypatch.setattr(cqr, "_query_goals", lambda status: ([], None))
    monkeypatch.setattr(cqr.sweep, "_read_board_window",
                        lambda hours: ([post("status", 1, tags=[G])], None))
    monkeypatch.setattr(cqr, "read_commits", lambda repo, days: (dict(one), None))
    monkeypatch.setattr(cqr, "read_log_rows", lambda since: ([], {}))
    assert cqr.main(["--json", "--repo", "/clone-a", "--repo", "/clone-b"]) == 0
    assert json.loads(capsys.readouterr().out)["sources"]["commits_naming_a_goal"] == 1


def test_main_prints_the_report_and_exits_1_when_a_source_is_unreadable(
        monkeypatch, capsys):
    monkeypatch.setattr(cqr, "_query_goals", lambda status: ([], None))
    monkeypatch.setattr(cqr.sweep, "_read_board_window",
                        lambda hours: ([], "board read failed: X"))
    monkeypatch.setattr(cqr, "read_commits", lambda repo, days: ({}, None))
    monkeypatch.setattr(cqr, "read_log_rows", lambda since: ([], {}))
    rc = cqr.main(["--json"])
    rep = json.loads(capsys.readouterr().out)
    assert rc == 1 and rep["unreadable"] == ["board read failed: X"]


def test_main_exits_2_without_a_report_when_the_goal_store_is_unreadable(
        monkeypatch, capsys):
    monkeypatch.setattr(cqr, "_query_goals",
                        lambda status: (None, f"goal query ({status}) failed: X"))
    rc = cqr.main([])
    out = capsys.readouterr()
    assert rc == 2 and out.out == "" and "goal query" in out.err


def test_main_exits_0_when_every_source_reads(monkeypatch, capsys):
    monkeypatch.setattr(cqr, "_query_goals", lambda status: ([], None))
    monkeypatch.setattr(cqr.sweep, "_read_board_window",
                        lambda hours: ([post("status", 1, tags=[G])], None))
    monkeypatch.setattr(cqr, "read_commits", lambda repo, days: ({}, None))
    monkeypatch.setattr(cqr, "read_log_rows", lambda since: ([], {}))
    assert cqr.main([]) == 0
    assert "NOW  0 in-progress claims" in capsys.readouterr().out
