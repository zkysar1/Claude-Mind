"""test_merge_record_audit.py — gap-042 / .

ANTI-VACUITY IS THE POINT OF THIS MODULE. The audit acquired EIGHT filters during
its forge, each one removing a class of false alarm that a real replay produced:
companion-archive moves, displaced_from aliases, terminal-at-pre-state, canonical
row form, precondition_unmet auto-clears, closed-since-pre-state, and supersession
via origin_signal. A filter chain tuned until everything passes is worthless — and
the acceptance run does now report 0 LOSS across 83 store files over a five-day
window, which is exactly what a broken audit would also report.

So every filter test here is PAIRED: one case the filter must swallow, and one it
must NOT. A filter that passes only the first half is indistinguishable from
`return CLEAN`.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mra = _load("_merge_record_audit", "merge_record_audit.py")


# ── the alarm path must exist at all ──────────────────────────────────────

def test_a_non_terminal_absent_record_is_an_alarm():
    pre = {"g-1": {"status": "pending", "priority": "HIGH", "title": "t"}}
    expected, alarm = mra._classify_absent(pre, ["g-1"])
    assert expected == []
    assert len(alarm) == 1 and alarm[0]["id"] == "g-1"


def test_a_terminal_absent_record_is_expected_not_an_alarm():
    """The other half: 71 of 72 absent ids on the real replay were terminal."""
    pre = {"g-2": {"status": "completed", "title": "t"}}
    expected, alarm = mra._classify_absent(pre, ["g-2"])
    assert len(expected) == 1 and alarm == []


def test_every_terminal_goal_status_is_terminal_here():
    """A pruned superseded goal read as LOSS while the goal store calls it closed."""
    tree = ast.parse((SCRIPTS / "aspirations.py").read_text(encoding="utf-8"))
    goal_terminal = next(ast.literal_eval(n.value) for n in tree.body
                         if isinstance(n, ast.Assign)
                         and getattr(n.targets[0], "id", "") == "TERMINAL_GOAL_STATUSES")
    assert goal_terminal <= mra.TERMINAL, goal_terminal - mra.TERMINAL
    pre = {"g-3": {"status": "superseded", "title": "t"},
           "g-4": {"status": "decomposed", "title": "t"}}
    expected, alarm = mra._classify_absent(pre, ["g-3", "g-4"])
    assert len(expected) == 2 and alarm == []


# ── filter 5: precondition_unmet auto-clears, human_blocked does not ──────

def test_dropped_human_blocked_defer_is_a_regression():
    pre = {"g-3": {"status": "pending", "defer_reason": "human_blocked: waiting on a person"}}
    post = {"g-3": {"status": "pending"}}
    regs = mra._regressions(pre, post)
    assert [r["kind"] for r in regs] == ["dropped_field"]


def test_dropped_precondition_defer_is_not_a_regression():
    """probe-before-defer rule 4 re-probes and clears these every iteration."""
    pre = {"g-4": {"status": "pending", "defer_reason": "precondition_unmet: window not full"}}
    post = {"g-4": {"status": "pending"}}
    assert mra._regressions(pre, post) == []


def test_a_goal_that_closed_since_the_pre_state_sheds_its_defer_without_alarm():
    pre = {"g-5": {"status": "pending", "defer_reason": "human_blocked: waiting"}}
    post = {"g-5": {"status": "completed"}}
    assert mra._regressions(pre, post) == []


def test_backward_lifecycle_is_still_caught_after_all_the_softening():
    """guard-424's measured damage: completed -> pending with the metadata stripped."""
    pre = {"g-6": {"status": "completed", "completed_by": "omni"}}
    post = {"g-6": {"status": "pending"}}
    kinds = sorted(r["kind"] for r in mra._regressions(pre, post))
    assert kinds == ["backward_lifecycle", "dropped_field"]


# ── filter 8: supersession via origin_signal, matched on the FIELD only ───

def test_origin_signal_supersession_is_recognised():
    idx = {"g-014-97": {"origin_signal": "residual:g-014-84"}}
    assert "g-014-84" in mra._superseded_ids(idx)


def test_an_id_in_PROSE_does_not_count_as_supersession():
    """guard-1017: ids appear as references inside descriptions and outcome_notes.
    A substring scan over record text would mark almost anything superseded, which
    would silently disable the whole audit."""
    idx = {"g-9": {"description": "supersedes g-014-84 eventually",
                   "outcome_note": "see g-014-84",
                   "origin_signal": "idea:something-else"}}
    assert "g-014-84" not in mra._superseded_ids(idx)


# ── filter 4/6: content identity, not byte identity ───────────────────────

def test_reserialized_rows_are_the_same_row():
    """26 'lost' meta-log rows on the real replay were key-reordered re-emissions."""
    a = '{"b": 2, "a": 1}'
    b = '{"a":1,"b":2}'
    assert mra._canon_row(a) == mra._canon_row(b)


def test_an_unparseable_row_falls_back_to_its_raw_text():
    """Conservative direction: it can over-report, never hide."""
    assert mra._canon_row("  not json  ") == "not json"


def test_a_genuinely_different_row_stays_different():
    assert mra._canon_row('{"a":1}') != mra._canon_row('{"a":2}')


# ── nested-goal indexing (guard-1017's structural half) ───────────────────

def test_aspirations_are_indexed_by_GOAL_not_by_line():
    """aspirations.jsonl is one line per ASPIRATION; the unit a line-wise merge
    reverts is the nested GOAL, so that is what must be indexed."""
    recs = [{"id": "asp-1", "goals": [{"id": "g-a"}, {"id": "g-b"}]},
            {"id": "asp-2", "goals": [{"id": "g-c"}]}]
    idx = mra._goal_index(recs)
    assert set(idx) == {"g-a", "g-b", "g-c"}


# ── the store list is discovered, never hardcoded ─────────────────────────

def test_store_list_comes_from_the_live_merge_handler_registry():
    h = mra._load_handlers()
    assert len(h) > 50, "registry looks truncated"
    assert "aspirations.jsonl" in h and "pipeline.jsonl" in h
    assert getattr(h["aspirations.jsonl"], "__name__", "") == "merge_aspirations"


def test_exit_codes_are_distinguishable():
    codes = [mra.RC_OK, mra.RC_LOSS, mra.RC_USAGE]
    assert len(set(codes)) == len(codes)


# ── fresh-eyes findings on this same module (F1, F2) ──────────────────────

def test_an_internal_fault_does_not_report_as_LOSS():
    """CPython exits 1 on an uncaught exception — which IS RC_LOSS. For a script
    whose exit code is meant to gate a post-merge path, a registry import failure
    or a missing git must not read as data loss (that is the fail-CLOSED direction
    iteration-push's own comments warn freezes framework sync for the box)."""
    import unittest.mock as mock
    with mock.patch.object(mra, "_load_handlers", side_effect=RuntimeError("boom")):
        rc = mra.main(["HEAD"])
    assert rc == mra.RC_INTERNAL
    assert mra.RC_INTERNAL != mra.RC_LOSS


def test_a_real_loss_still_reports_LOSS_after_that_change():
    """Anti-vacuity for the test above: catching everything must not catch the
    verdict itself."""
    pre = {"g-x": {"status": "pending", "priority": "HIGH", "title": "t"}}
    _, alarm = mra._classify_absent(pre, ["g-x"])
    assert len(alarm) == 1


def test_backward_lifecycle_is_caught_on_stage_keyed_stores_too():
    """pipeline records key on `stage` and carry NO `status`. A hardcoded
    .get("status") made this check silently inert on a store guard-424 names
    explicitly."""
    pre = {"h1": {"stage": "archived"}}
    post = {"h1": {"stage": "active"}}
    regs = mra._regressions(pre, post)
    assert [r["kind"] for r in regs] == ["backward_lifecycle"]
    assert regs[0]["field"] == "stage"


def test_a_forward_stage_move_is_not_a_regression():
    """The pair: the stage-aware check must not fire on normal progression."""
    assert mra._regressions({"h2": {"stage": "active"}},
                            {"h2": {"stage": "archived"}}) == []


def test_absent_classification_reads_stage_when_there_is_no_status():
    pre = {"h3": {"stage": "archived"}, "h4": {"stage": "active"}}
    expected, alarm = mra._classify_absent(pre, ["h3", "h4"])
    assert [e["id"] for e in expected] == ["h3"]
    assert [a["id"] for a in alarm] == ["h4"]


# ── : three designed merge outcomes the audit misread ──────────
#
# The record shapes are the LITERAL ones from the goal's description (guard-920),
# measured on downstream merges 9976a960f and 4ff06815e, on 2026-09-17, and an alpha
# carrier drain of 2026-10-28. Every EXCULPATORY class (RENUMBER, EVICTED) is
# PAIRED with the case it must not excuse: an exemption tested only on the record
# it swallows is indistinguishable from `return CLEAN` (rb-6496).

def _goal(gid, status="pending", created_at="2026-09-27T10:00:00", title=None, **kw):
    rec = {"id": gid, "status": status, "created_at": created_at,
           "title": title or ("title of " + gid)}
    rec.update(kw)
    return rec


# (a) RENUMBER

def test_a_renumbered_goal_is_judged_at_its_new_id_not_at_its_old_one():
    """Downstream merge 9976a960f:  and  read 'completed -> pending' (LOSS).
    The merge had renumbered both (displaced_from the old ids) and both were still
    completed; the old ids now held the other side's PENDING goals."""
    pre = {"g-001-1033": _goal("g-001-1033", "completed", "2026-09-20T01:00:00", completed_by="omni"),
           "g-001-1034": _goal("g-001-1034", "completed", "2026-09-20T02:00:00", completed_by="omni")}
    post = {"g-001-1033": _goal("g-001-1033", created_at="2026-09-27T05:00:00"),
            "g-001-1034": _goal("g-001-1034", created_at="2026-09-27T06:00:00"),
            "g-001-1038": _goal("g-001-1038", "completed", "2026-09-20T01:00:00",
                                "title of g-001-1033", completed_by="omni",
                                displaced_from="g-001-1033"),
            "g-001-1039": _goal("g-001-1039", "completed", "2026-09-20T02:00:00",
                                "title of g-001-1034", completed_by="omni",
                                displaced_from="g-001-1034")}
    rmap = mra._renumber_map(pre, post)
    assert rmap == {"g-001-1033": ("g-001-1038", "displaced_from"),
                    "g-001-1034": ("g-001-1039", "displaced_from")}
    assert mra._regressions(pre, post, rmap) == []
    # the pair: the id-keyed comparison alone is exactly the false LOSS that was measured
    plain = mra._regressions(pre, post)
    assert sorted(r["id"] for r in plain if r["kind"] == "backward_lifecycle") == \
        ["g-001-1033", "g-001-1034"]


def test_a_genuine_completed_to_pending_on_the_same_id_still_reports():
    """The goal's own pair: no successor means no excuse."""
    pre = {"g-6": _goal("g-6", "completed", alloc_nonce="aaa111aaa111", completed_by="omni")}
    post = {"g-6": _goal("g-6", "pending", alloc_nonce="aaa111aaa111")}
    rmap = mra._renumber_map(pre, post)
    assert rmap == {}
    kinds = sorted(r["kind"] for r in mra._regressions(pre, post, rmap))
    assert kinds == ["backward_lifecycle", "dropped_field"]


def test_a_different_goal_at_the_old_id_with_no_successor_is_not_excused():
    pre = {"g-7": _goal("g-7", "completed", completed_by="omni")}
    post = {"g-7": _goal("g-7", "pending", "2026-09-28T00:00:00", "another goal")}
    assert mra._renumber_map(pre, post) == {}
    assert "backward_lifecycle" in [r["kind"] for r in mra._regressions(pre, post, {})]


def test_the_nonce_finds_a_goal_that_moved_twice_where_displaced_from_cannot():
    """alpha carrier drain, 2026-10-28: nonce a30ada989929 with displaced_from 
    sat at g-001-443 on HEAD and at g-001-445 in the merge-tree result. displaced_from
    names the FIRST hop, so nothing in the post-state names g-001-443."""
    pre = {"g-001-443": _goal("g-001-443", alloc_nonce="a30ada989929",
                              displaced_from="g-001-439", title="the displaced queue goal")}
    post = {"g-001-443": _goal("g-001-443", alloc_nonce="512d8860580a",
                               created_at="2026-10-28T09:00:00", title="the tip's own goal"),
            "g-001-445": _goal("g-001-445", alloc_nonce="a30ada989929",
                               displaced_from="g-001-439", title="the displaced queue goal")}
    assert not any("g-001-443" in mra._displaced_from_ids(r) for r in post.values())
    assert mra._renumber_map(pre, post) == {"g-001-443": ("g-001-445", "alloc_nonce")}


def test_displaced_from_alone_does_not_make_a_goal_the_successor():
    """guard-1896: a cross-agent id re-allocation re-keys a genuinely DIFFERENT goal and
    records displaced_from too. Without the created_at and title match it is not ours."""
    pre = {"g-9": _goal("g-9", "completed", "2026-09-01T00:00:00", "the goal that closed")}
    post = {"g-9": _goal("g-9", created_at="2026-09-28T00:00:00", title="the other side's goal"),
            "g-12": _goal("g-12", created_at="2026-09-02T00:00:00", title="an unrelated goal",
                          displaced_from="g-9")}
    assert mra._renumber_map(pre, post) == {}


def test_a_goal_that_kept_its_id_is_never_renumbered():
    pre = {"g-2": _goal("g-2", alloc_nonce="n2n2n2n2n2n2")}
    post = {"g-2": _goal("g-2", "completed", alloc_nonce="n2n2n2n2n2n2"),
            "g-3": _goal("g-3", alloc_nonce="n2n2n2n2n2n2")}
    assert mra._renumber_map(pre, post) == {}


def test_a_nonce_that_matches_two_goals_is_not_guessed():
    pre = {"g-5": _goal("g-5", alloc_nonce="n5n5n5n5n5n5")}
    post = {"g-8": _goal("g-8", alloc_nonce="n5n5n5n5n5n5"),
            "g-9": _goal("g-9", alloc_nonce="n5n5n5n5n5n5")}
    assert mra._renumber_map(pre, post) == {}


def test_a_renumbered_goal_whose_old_id_is_vacant_is_found_too():
    pre = {"g-5": _goal("g-5", alloc_nonce="n5n5n5n5n5n5")}
    post = {"g-8": _goal("g-8", alloc_nonce="n5n5n5n5n5n5")}
    assert mra._renumber_map(pre, post) == {"g-5": ("g-8", "alloc_nonce")}


def test_a_renumbered_goal_that_really_regressed_at_its_new_id_is_still_reported():
    """The exculpation moves the comparison, it does not remove it."""
    pre = {"g-1": _goal("g-1", "completed", alloc_nonce="n1n1n1n1n1n1", completed_by="omni")}
    post = {"g-1": _goal("g-1", alloc_nonce="n2n2n2n2n2n2",
                         created_at="2026-09-28T00:00:00", title="other"),
            "g-4": _goal("g-4", "pending", alloc_nonce="n1n1n1n1n1n1")}
    regs = mra._regressions(pre, post, mra._renumber_map(pre, post))
    assert [(r["id"], r["renumbered_to"]) for r in regs
            if r["kind"] == "backward_lifecycle"] == [("g-1", "g-4")]


# (b) FORK

def _guard(gid, rule, created="2026-09-01T10:00:00", **kw):
    rec = {"id": gid, "created": created, "rule": rule, "status": "active"}
    rec.update(kw)
    return rec


def test_the_stale_half_of_a_rule_fork_is_reported_as_a_fork():
    """Downstream merge 9976a960f: guardrails.jsonl rated CLEAN with guard-2182 (the stale copy,
    carrying a retracted claim) counted among 10 gains."""
    pre = {"guard-2181": _guard("guard-2181", "old rule with the retracted claim")}
    post = {"guard-2181": _guard("guard-2181", "the edited rule"),
            "guard-2182": _guard("guard-2182", "old rule with the retracted claim",
                                 displaced_from="guard-2181")}
    assert mra._forks(pre, post) == [{"id": "guard-2182", "kind": "fork", "of": "guard-2181",
                                      "created": "2026-09-01T10:00:00"}]


def test_an_unrelated_collision_reid_is_not_a_fork():
    """The pair: a collision between two DIFFERENT records is re-id'd with displaced_from
    too, but they were created at different moments."""
    pre = {"guard-10": _guard("guard-10", "first rule")}
    post = {"guard-10": _guard("guard-10", "first rule"),
            "guard-11": _guard("guard-11", "a different rule", created="2026-09-02T11:00:00",
                               displaced_from="guard-10")}
    assert mra._forks(pre, post) == []


def test_a_fork_pair_that_was_already_in_the_pre_state_is_not_new():
    both = {"guard-1": _guard("guard-1", "edited"),
            "guard-2": _guard("guard-2", "stale", displaced_from="guard-1")}
    assert mra._forks(both, both) == []


def test_a_displaced_record_without_a_created_value_is_not_called_a_fork():
    pre = {"guard-1": {"id": "guard-1", "rule": "r"}}
    post = {"guard-1": {"id": "guard-1", "rule": "r"},
            "guard-2": {"id": "guard-2", "rule": "r", "displaced_from": "guard-1"}}
    assert mra._forks(pre, post) == []


# (c) EVICTED

def test_evicted_ids_are_read_the_way_the_merge_layer_writes_them():
    """The audit's notion of 'evicted' is the merge layer's: take the census the real
    merge produces and read it back."""
    cm = _load("_cm_for_evicted_test", "coordination_merge.py")
    a = {"id": "asp-001", "title": "t", "status": "active", "goals": [],
         "archived_census": {"evicted_ids": {"completed": ["g-001-1"]}}}
    b = {"id": "asp-001", "title": "t", "status": "active", "goals": [],
         "archived_census": {"evicted_ids": {"completed": ["g-001-2"], "skipped": ["g-001-3"]}}}
    merged = cm._merge_aspiration_record(a, b)
    assert mra._evicted_ids([merged]) == {"g-001-1", "g-001-2", "g-001-3"}


def test_a_malformed_census_degrades_to_no_tombstones():
    recs = [{"id": "asp-1", "archived_census": {"evicted_ids": "not a dict"}},
            {"id": "asp-2", "archived_census": {"evicted_ids": {"completed": "not a list"}}},
            {"id": "asp-3"}, "not a dict"]
    assert mra._evicted_ids(recs) == set()


# ── the same three classes through audit_store and the CLI, on a real repo ─

def _repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()

    def git(*a):
        return subprocess.run(["git", "-c", "user.email=t@example.test", "-c", "user.name=t",
                               "-c", "commit.gpgsign=false", *a],
                              cwd=root, capture_output=True, text=True, check=True).stdout.strip()
    git("init", "-q")
    monkeypatch.setattr(mra, "PROJECT_ROOT", root)

    def commit(path, text):
        p = root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        git("add", path)
        git("commit", "-q", "-m", "c")
        return git("rev-parse", "HEAD")
    return commit


def _asp(*goals, evicted=None):
    rec = {"id": "asp-001", "goals": list(goals)}
    if evicted:
        rec["archived_census"] = {"evicted_ids": evicted}
    return json.dumps(rec) + "\n"


def _jsonl(*recs):
    return "".join(json.dumps(r) + "\n" for r in recs)


ASP = "agents/x/aspirations.jsonl"
GUARD = "world/guardrails.jsonl"


def test_audit_store_calls_a_renumber_clean_and_a_vanished_successor_loss(tmp_path, monkeypatch):
    commit = _repo(tmp_path, monkeypatch)
    pre_goals = [_goal("g-001-1033", "completed", "2026-09-20T01:00:00", completed_by="omni")]
    pre = commit(ASP, _asp(*pre_goals))
    other = _goal("g-001-1033", created_at="2026-09-27T05:00:00", title="the other side's goal")
    moved = _goal("g-001-1038", "completed", "2026-09-20T01:00:00", "title of g-001-1033",
                  completed_by="omni", displaced_from="g-001-1033")
    post = commit(ASP, _asp(other, moved))
    res = mra.audit_store(pre, ASP, "merge_aspirations", post)
    assert (res["verdict"], res["renumber_count"], res["regression_count"]) == ("CLEAN", 1, 0)
    assert res["renumbered"] == [{"id": "g-001-1033", "to": "g-001-1038", "by": "displaced_from"}]
    # the pair: the same shape with the successor's trail removed IS the damage guard-424 means
    bare = dict(moved)
    del bare["displaced_from"]
    post2 = commit(ASP, _asp(other, bare))
    res2 = mra.audit_store(pre, ASP, "merge_aspirations", post2)
    assert (res2["verdict"], res2["renumber_count"]) == ("LOSS", 0)
    assert res2["regression_count"] >= 1


def test_audit_store_calls_a_fork_loss_and_an_unrelated_collision_clean(tmp_path, monkeypatch):
    commit = _repo(tmp_path, monkeypatch)
    pre = commit(GUARD, _jsonl(_guard("guard-1", "old rule with the retracted claim")))
    fork = _jsonl(_guard("guard-1", "the edited rule"),
                  _guard("guard-2", "old rule with the retracted claim", displaced_from="guard-1"))
    res = mra.audit_store(pre, GUARD, "merge_guardrails", commit(GUARD, fork))
    assert (res["verdict"], res["fork_count"], res["regression_count"]) == ("LOSS", 1, 0)
    assert res["forks"][0]["id"] == "guard-2"
    collision = _jsonl(_guard("guard-1", "old rule with the retracted claim"),
                       _guard("guard-2", "another rule", created="2026-09-03T00:00:00",
                              displaced_from="guard-1"))
    res2 = mra.audit_store(pre, GUARD, "merge_guardrails", commit(GUARD, collision))
    assert (res2["verdict"], res2["fork_count"]) == ("CLEAN", 0)


def test_audit_store_excuses_an_evicted_goal_and_still_alarms_on_a_vanished_one(tmp_path, monkeypatch):
    """Downstream, 2026-09-17: 28 goals finished and evicted during a stale clone's gap read as lost."""
    commit = _repo(tmp_path, monkeypatch)
    pre = commit(ASP, _asp(_goal("g-001-5"), _goal("g-001-6", title="the one that vanished")))
    kept = commit(ASP, _asp(evicted={"completed": ["g-001-5", "g-001-6"]}))
    res = mra.audit_store(pre, ASP, "merge_aspirations", kept)
    assert (res["verdict"], res["absent_evicted"], res["alarm_count"]) == ("CLEAN", 2, 0)
    # the pair: only the ids the census names are excused
    partial = commit(ASP, _asp(evicted={"completed": ["g-001-5"]}))
    res2 = mra.audit_store(pre, ASP, "merge_aspirations", partial)
    assert (res2["verdict"], res2["absent_evicted"], res2["alarm_count"]) == ("LOSS", 1, 1)
    assert [a["id"] for a in res2["alarm_ids"]] == ["g-001-6"]


def test_the_cli_text_names_a_fork_in_the_verdict(tmp_path, monkeypatch, capsys):
    commit = _repo(tmp_path, monkeypatch)
    pre = commit(GUARD, _jsonl(_guard("guard-1", "old rule")))
    post = commit(GUARD, _jsonl(_guard("guard-1", "edited rule"),
                                _guard("guard-2", "old rule", displaced_from="guard-1")))
    rc = mra.main([pre, "--post", post])
    out = capsys.readouterr().out
    assert rc == mra.RC_LOSS
    assert "FORK" in out and "guard-2" in out and "GENUINE LOSS" in out


# ── the conditions INSIDE each exemption, each with the case it must not excuse ──
# (an exemption whose own guard is never exercised cannot be told from one that always
# fires, rb-6496: each test below pins a condition a mutant can delete)

def test_the_same_key_at_another_id_without_a_displaced_from_is_not_a_renumber():
    """The legacy match needs BOTH halves: (created_at, title) AND a displaced_from naming
    the old id. A goal with the same key at another id and no trail is not evidence."""
    pre = {"g-5": _goal("g-5", "completed", "2026-09-01T00:00:00", "the closed goal")}
    post = {"g-5": _goal("g-5", created_at="2026-09-28T00:00:00", title="the other side's goal"),
            "g-8": _goal("g-8", "completed", "2026-09-01T00:00:00", "the closed goal")}
    assert mra._renumber_map(pre, post) == {}


def test_a_legacy_match_that_two_goals_satisfy_is_not_guessed():
    pre = {"g-5": _goal("g-5", "completed", "2026-09-01T00:00:00", "the closed goal")}
    twin = dict(created_at="2026-09-01T00:00:00", title="the closed goal",
                status="completed", displaced_from="g-5")
    post = {"g-5": _goal("g-5", created_at="2026-09-28T00:00:00", title="other"),
            "g-8": _goal("g-8", **twin), "g-9": _goal("g-9", **twin)}
    assert mra._renumber_map(pre, post) == {}


def test_an_ambiguous_nonce_is_not_resolved_by_the_legacy_match_instead():
    """Two goals carry the nonce, so the nonce says nothing; one of them also satisfies
    the legacy rule. Picking it would be a guess dressed as the weaker identity."""
    pre = {"g-5": _goal("g-5", "completed", "2026-09-01T00:00:00", "the closed goal",
                        alloc_nonce="n5n5n5n5n5n5")}
    post = {"g-5": _goal("g-5", created_at="2026-09-28T00:00:00", title="other",
                         alloc_nonce="n0n0n0n0n0n0"),
            "g-8": _goal("g-8", "completed", "2026-09-01T00:00:00", "the closed goal",
                         alloc_nonce="n5n5n5n5n5n5", displaced_from="g-5"),
            "g-9": _goal("g-9", alloc_nonce="n5n5n5n5n5n5")}
    assert mra._renumber_map(pre, post) == {}


def test_an_unknown_relation_keeps_the_id_comparison():
    """A record at the same id that carries neither identity says nothing about whether
    it is the same goal, so the audit compares by id as it did before: the completed ->
    pending move stays visible rather than being excused on a guess."""
    pre = {"g-2": {"id": "g-2", "status": "completed", "alloc_nonce": "n2n2n2n2n2n2"}}
    post = {"g-2": {"id": "g-2", "status": "pending"},
            "g-3": _goal("g-3", alloc_nonce="n2n2n2n2n2n2")}
    assert mra._goal_relation(pre["g-2"], post["g-2"]) == "unknown"
    assert mra._renumber_map(pre, post) == {}
    assert [r["kind"] for r in mra._regressions(pre, post)] == ["backward_lifecycle"]


def test_a_list_valued_displaced_from_is_read_like_a_string_one():
    pre = {"guard-1": _guard("guard-1", "old rule")}
    post = {"guard-1": _guard("guard-1", "the edited rule"),
            "guard-2": _guard("guard-2", "old rule", displaced_from=["guard-1"])}
    assert [f["id"] for f in mra._forks(pre, post)] == ["guard-2"]


def test_a_record_that_names_itself_is_not_a_fork_of_itself():
    post = {"guard-3": _guard("guard-3", "a rule", displaced_from="guard-3")}
    assert mra._forks({}, post) == []


def test_audit_store_finds_a_goal_that_moved_twice_though_its_old_id_is_vacant(tmp_path, monkeypatch):
    """alpha carrier drain, 2026-10-28: nothing in the post-state names 
    (displaced_from names the first hop, g-001-439), so only the nonce reaches it."""
    commit = _repo(tmp_path, monkeypatch)
    moved = dict(alloc_nonce="a30ada989929", displaced_from="g-001-439",
                 title="the displaced queue goal")
    pre = commit(ASP, _asp(_goal("g-001-443", **moved)))
    post = commit(ASP, _asp(_goal("g-001-445", **moved)))
    res = mra.audit_store(pre, ASP, "merge_aspirations", post)
    assert (res["verdict"], res["renumber_count"], res["alarm_count"]) == ("CLEAN", 1, 0)
    assert res["renumbered"] == [{"id": "g-001-443", "to": "g-001-445", "by": "alloc_nonce"}]
    # the pair: the same pre-state with no holder of the nonce is loss
    gone = commit(ASP, _asp(_goal("g-001-445", alloc_nonce="0123456789ab",
                                  created_at="2026-10-28T09:00:00", title="someone else's goal")))
    res2 = mra.audit_store(pre, ASP, "merge_aspirations", gone)
    assert (res2["verdict"], res2["renumber_count"], res2["alarm_count"]) == ("LOSS", 0, 1)


def test_the_cli_text_counts_a_renumber_and_an_eviction_without_calling_them_loss(
        tmp_path, monkeypatch, capsys):
    commit = _repo(tmp_path, monkeypatch)
    pre = commit(ASP, _asp(_goal("g-001-1033", "completed", "2026-09-20T01:00:00", completed_by="omni"),
                           _goal("g-001-7")))
    other = _goal("g-001-1033", created_at="2026-09-27T05:00:00", title="the other side's goal")
    moved = _goal("g-001-1038", "completed", "2026-09-20T01:00:00", "title of g-001-1033",
                  completed_by="omni", displaced_from="g-001-1033")
    post = commit(ASP, _asp(other, moved, evicted={"completed": ["g-001-7"]}))
    rc = mra.main([pre, "--post", post])
    out = capsys.readouterr().out
    assert rc == mra.RC_OK
    assert "RENUMBER 1" in out and "EVICTED 1" in out and "NOTHING LOST" in out
    assert "GENUINE LOSS" not in out


# ── (d) RELEASE: a terminal field the OTHER side cleared on purpose ───────────
#
# The merge fixtures build REAL two-parent commits: base -> (theirs | ours) -> a merge
# whose tree holds exactly the `post` text the test states (built with `-s ours`, then the
# file is overwritten), so each side's content is literal and git's line merge is not in
# the way. The shapes are the two downstream merges the goal cites.

DEFER = "blocked_on_dependency: g-016-371 not yet done"


def _three_way(tmp_path, monkeypatch, path, base, ours, theirs, post,
               in_progress=False, unrelated=False):
    """Returns (pre sha, post sha). in_progress leaves the merge uncommitted with `post` in the
    working tree (post sha None); unrelated makes `theirs` a separate root, so there is no base."""
    root = tmp_path / "repo3"
    root.mkdir()

    def git(*a):
        return subprocess.run(["git", "-c", "user.email=t@example.test", "-c", "user.name=t",
                               "-c", "commit.gpgsign=false", *a],
                              cwd=root, capture_output=True, text=True, check=True).stdout.strip()

    def put(text):
        p = root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        git("add", path)

    git("init", "-q")
    git("symbolic-ref", "HEAD", "refs/heads/main")
    put(base)
    git("commit", "-q", "--allow-empty", "-m", "base")
    git("checkout", "-q", "--orphan", "theirs") if unrelated else git("checkout", "-q", "-b", "theirs")
    put(theirs)
    git("commit", "-q", "--allow-empty", "-m", "theirs")
    git("checkout", "-q", "main")
    put(ours)
    git("commit", "-q", "--allow-empty", "-m", "ours")
    pre = git("rev-parse", "HEAD")
    git("merge", "-q", "--no-ff", "--no-commit", "-s", "ours",
        *(["--allow-unrelated-histories"] if unrelated else []), "theirs")
    put(post)
    monkeypatch.setattr(mra, "PROJECT_ROOT", root)
    if in_progress:
        return pre, None
    git("commit", "-q", "-m", "merge")
    return pre, git("rev-parse", "HEAD")


def test_a_defer_the_other_side_cleared_on_purpose_is_a_release_not_loss(tmp_path, monkeypatch):
    """Downstream merge dc18f1d81: 's defer was cleared on the other box two minutes after
    its dependency completed; the merge took that edit and the audit exited 1."""
    held, cleared = _asp(_goal("g-016-348", defer_reason=DEFER)), _asp(_goal("g-016-348"))
    pre, post = _three_way(tmp_path, monkeypatch, ASP, held, held, cleared, cleared)
    res = mra.audit_store(pre, ASP, "merge_aspirations", post)
    assert (res["verdict"], res["release_count"], res["regression_count"]) == ("CLEAN", 1, 0)
    assert res["released"] == [{"id": "g-016-348", "kind": "dropped_field",
                                "field": "defer_reason", "was": DEFER}]


def test_a_human_blocked_defer_released_by_a_human_answer_is_a_release_too(tmp_path, monkeypatch):
    """Downstream merge 530e322a1: four human_blocked defers cleared on the other box when the owner's
    answer was applied. A rule that exempts by defer prefix still flags them."""
    ids = ["g-009-198", "g-010-84", "g-010-88", "g-029-47"]
    held = _asp(*[_goal(i, defer_reason="human_blocked: waiting on the owner") for i in ids])
    cleared = _asp(*[_goal(i) for i in ids])
    pre, post = _three_way(tmp_path, monkeypatch, ASP, held, held, cleared, cleared)
    res = mra.audit_store(pre, ASP, "merge_aspirations", post)
    assert (res["verdict"], res["release_count"], res["regression_count"]) == ("CLEAN", 4, 0)


def test_a_defer_our_side_changed_since_the_base_is_not_a_release(tmp_path, monkeypatch):
    """The 'pre equals base' half: we re-decided the defer after the base, so the merge
    dropping it did not take an edit we had left alone."""
    base = _asp(_goal("g-1", defer_reason="blocked_on_dependency: g-2"))
    ours = _asp(_goal("g-1", defer_reason="human_blocked: re-decided on our side"))
    cleared = _asp(_goal("g-1"))
    pre, post = _three_way(tmp_path, monkeypatch, ASP, base, ours, cleared, cleared)
    res = mra.audit_store(pre, ASP, "merge_aspirations", post)
    assert (res["verdict"], res["release_count"], res["regression_count"]) == ("LOSS", 0, 1)


def test_a_defer_the_other_side_still_holds_is_not_a_release_when_the_merge_drops_it(
        tmp_path, monkeypatch):
    """The 'post equals theirs' half: guard-424's damage, a merge that strips a field both
    parents still carry."""
    held = _asp(_goal("g-1", defer_reason=DEFER))
    pre, post = _three_way(tmp_path, monkeypatch, ASP, held, held, held, _asp(_goal("g-1")))
    res = mra.audit_store(pre, ASP, "merge_aspirations", post)
    assert (res["verdict"], res["release_count"], res["regression_count"]) == ("LOSS", 0, 1)


def test_a_dropped_defer_with_no_merge_behind_it_is_still_loss(tmp_path, monkeypatch):
    commit = _repo(tmp_path, monkeypatch)
    pre = commit(ASP, _asp(_goal("g-1", defer_reason=DEFER)))
    post = commit(ASP, _asp(_goal("g-1")))
    res = mra.audit_store(pre, ASP, "merge_aspirations", post)
    assert (res["verdict"], res["release_count"], res["regression_count"]) == ("LOSS", 0, 1)


def test_a_release_is_read_from_a_merge_still_in_progress(tmp_path, monkeypatch):
    held, cleared = _asp(_goal("g-1", defer_reason=DEFER)), _asp(_goal("g-1"))
    pre, _ = _three_way(tmp_path, monkeypatch, ASP, held, held, cleared, cleared, in_progress=True)
    res = mra.audit_store(pre, ASP, "merge_aspirations")
    assert (res["verdict"], res["release_count"]) == ("CLEAN", 1)


def test_a_release_is_read_from_the_head_merge_when_the_post_state_is_the_working_tree(
        tmp_path, monkeypatch):
    """The wiring shape: the merge is committed, ORIG_HEAD is the pre-state, post is the tree."""
    held, cleared = _asp(_goal("g-1", defer_reason=DEFER)), _asp(_goal("g-1"))
    pre, _ = _three_way(tmp_path, monkeypatch, ASP, held, held, cleared, cleared)
    res = mra.audit_store(pre, ASP, "merge_aspirations")
    assert (res["verdict"], res["release_count"]) == ("CLEAN", 1)


def test_unrelated_histories_have_no_base_so_no_release_is_claimed(tmp_path, monkeypatch):
    held, cleared = _asp(_goal("g-1", defer_reason=DEFER)), _asp(_goal("g-1"))
    pre, post = _three_way(tmp_path, monkeypatch, ASP, held, held, cleared, cleared, unrelated=True)
    assert mra._merge_inputs(pre, post) == (None, None)
    res = mra.audit_store(pre, ASP, "merge_aspirations", post)
    assert (res["verdict"], res["release_count"]) == ("LOSS", 0)


def test_merge_inputs_names_the_other_parent_and_refuses_what_is_not_a_two_parent_merge(
        tmp_path, monkeypatch):
    text = _asp(_goal("g-1"))
    pre, post = _three_way(tmp_path, monkeypatch, ASP, text, text, text, text)

    def rev(spec):
        return mra._git("rev-parse", spec).stdout.strip()
    base, theirs = rev(pre + "~1"), rev(post + "^2")
    assert mra._merge_inputs(pre, post) == (base, theirs)
    assert mra._merge_inputs(theirs, post) == (base, pre)   # pre is whichever parent it is
    assert mra._merge_inputs(pre, pre) == (None, None)      # a plain commit
    assert mra._merge_inputs(base, post) == (None, None)    # not a parent of the post commit
    for _ in range(2):                                      # a plain commit two steps after pre
        mra._git("-c", "user.email=t@example.test", "-c", "user.name=t", "-c", "commit.gpgsign=false",
                 "commit", "--allow-empty", "-q", "-m", "later")
    assert mra._merge_inputs(post, rev("HEAD")) == (None, None)


def test_an_octopus_merge_is_not_read_as_a_two_sided_one(monkeypatch):
    class Out:
        def __init__(self, stdout, returncode=0):
            self.stdout, self.returncode = stdout, returncode

    def fake_git(*args, **kwargs):
        if args[0] == "rev-list":
            return Out("post-sha pre-sha other-a other-b\n")
        return Out("base-sha\n") if args[0] == "merge-base" else Out("", 1)
    monkeypatch.setattr(mra, "_git", fake_git)
    assert mra._merge_inputs("pre-sha", "post-sha") == (None, None)


def test_split_released_leaves_a_renumbered_goal_and_a_lifecycle_move_reported():
    pre = {"g-1": _goal("g-1", "completed", completed_by="omni")}
    base = {"g-1": _goal("g-1", "completed", completed_by="omni")}
    theirs = {"g-1": {"id": "g-1", "title": "t"}}           # no status, no completed_by
    dropped = {"id": "g-1", "kind": "dropped_field", "field": "completed_by", "was": "omni"}
    assert mra._split_released([dropped], pre, base, theirs) == ([], [dropped])
    # the pairs: each of these is reported, never released
    moved = dict(dropped, renumbered_to="g-4")
    life = {"id": "g-1", "kind": "backward_lifecycle", "field": "status",
            "from": "completed", "to": "pending"}
    assert mra._split_released([moved, life], pre, base, theirs) == ([moved, life], [])
    assert mra._split_released([dropped], pre, {}, theirs) == ([dropped], [])      # absent at base
    assert mra._split_released([dropped], pre, base, {}) == ([dropped], [])        # absent in theirs
    assert mra._split_released([dropped], pre, None, theirs) == ([dropped], [])    # no file at base


def test_a_release_in_the_same_store_never_silences_a_fork(tmp_path, monkeypatch):
    """The soak's hazard: a 'theirs changed it' reading must not eat the fork alarm. The
    store holds a released defer AND the stale half of a rule edit; the verdict is LOSS."""
    held = _jsonl(_guard("guard-1", "old rule with the retracted claim", defer_reason=DEFER))
    theirs = _jsonl(_guard("guard-1", "the edited rule"))
    post = _jsonl(_guard("guard-1", "the edited rule"),
                  _guard("guard-2", "old rule with the retracted claim",
                         defer_reason=DEFER, displaced_from="guard-1"))
    pre, post_sha = _three_way(tmp_path, monkeypatch, GUARD, held, held, theirs, post)
    res = mra.audit_store(pre, GUARD, "merge_guardrails", post_sha)
    assert (res["verdict"], res["fork_count"], res["release_count"], res["regression_count"]) == \
        ("LOSS", 1, 1, 0)


def test_the_cli_text_counts_a_release_without_calling_it_loss(tmp_path, monkeypatch, capsys):
    held, cleared = _asp(_goal("g-1", defer_reason=DEFER)), _asp(_goal("g-1"))
    pre, post = _three_way(tmp_path, monkeypatch, ASP, held, held, cleared, cleared)
    rc = mra.main([pre, "--post", post])
    out = capsys.readouterr().out
    assert rc == mra.RC_OK
    assert "RELEASE 1" in out and "NOTHING LOST" in out and "GENUINE LOSS" not in out


# ── the git driver's three ledgers () ──────────────────────────────
#
# merge_bytes routes experience.jsonl, experience-archive.jsonl and journal.jsonl to the driver's own
# three-way rule BEFORE it asks the registry this audit reads, so those stores were never audited: a
# merge that put an old copy of an edited experience record back reported loss 0. Same discipline as
# the rest of this module: every class the audit must report sits beside the neighbour it must
# swallow, and each fixture carries an UNCHANGED record, because a revert check that fires on every
# record the merge left alone is indistinguishable from one that works.

EXP = "agents/x/experience.jsonl"
EXPA = "agents/x/experience-archive.jsonl"
JRN = "agents/x/journal.jsonl"


def _exp(rid, **kw):
    return {"id": rid, "title": f"title of {rid}", "status": "active",
            "retrieval_stats": {"retrieval_count": 0}, **kw}


def _row(n):
    """A journal row: the journal carries no id, so the driver keys it by its whole content."""
    return {"date": f"2026-11-0{n}", "entry": f"what happened on day {n}"}


def _audit_driver_ledger(tmp_path, monkeypatch, path, base, ours, theirs, post):
    """audit_store's verdict on the driver ledger `path` after a REAL merge whose four states are
    lists of records."""
    pre, post_sha = _three_way(tmp_path, monkeypatch, path, _jsonl(*base), _jsonl(*ours),
                               _jsonl(*theirs), _jsonl(*post))
    return mra.audit_store(pre, path, mra.DRIVER_HANDLER, post_sha)


def test_the_driver_ledgers_are_read_from_the_driver_not_listed_here():
    ledgers = mra._load_driver_dispatch()
    assert set(ledgers) == {"experience.jsonl", "experience-archive.jsonl", "journal.jsonl"}
    assert {h.__name__ for h in ledgers.values()} == {mra.DRIVER_HANDLER}


def test_an_edit_by_theirs_that_the_merge_put_back_is_a_reverted_edit(tmp_path, monkeypatch):
    """The incident the driver's own docstring records: an experience-archive correction silently
    reverted to its pre-edit form. Ours is untouched, so the merge result EQUALS the pre-state: a
    short-circuit on that equality would hide exactly this. The theirs edit also bumps a counter,
    which must not be reported as an edited field."""
    old, keep = _exp("exp-1"), _exp("exp-9")
    new = _exp("exp-1", title="corrected", retrieval_stats={"retrieval_count": 7})
    res = _audit_driver_ledger(tmp_path, monkeypatch, EXPA, [old, keep], [old, keep],
                               [new, keep], [old, keep])
    assert (res["verdict"], res["regression_count"], res["alarm_count"]) == ("LOSS", 1, 0)
    assert res["regressions"] == [{"id": "exp-1", "kind": "reverted_edit",
                                   "edited_by": "theirs", "fields": ["title"]}]


def test_an_edit_by_theirs_that_the_merge_carried_is_clean(tmp_path, monkeypatch):
    """The pair of the test above: the same inputs with the edit in the result."""
    old, keep = _exp("exp-1"), _exp("exp-9")
    new = _exp("exp-1", title="corrected", retrieval_stats={"retrieval_count": 7})
    res = _audit_driver_ledger(tmp_path, monkeypatch, EXPA, [old, keep], [old, keep],
                               [new, keep], [new, keep])
    assert (res["verdict"], res["regression_count"], res["alarm_count"]) == ("CLEAN", 0, 0)


def test_an_edit_by_ours_that_the_merge_put_back_is_a_reverted_edit(tmp_path, monkeypatch):
    old, keep = _exp("exp-1"), _exp("exp-9")
    new = _exp("exp-1", title="corrected")
    res = _audit_driver_ledger(tmp_path, monkeypatch, EXP, [old, keep], [new, keep],
                               [old, keep], [old, keep])
    assert (res["verdict"], res["regression_count"]) == ("LOSS", 1)
    assert [(r["edited_by"], r["fields"]) for r in res["regressions"]] == [("ours", ["title"])]


def test_an_edit_by_ours_that_the_merge_carried_is_clean(tmp_path, monkeypatch):
    old, keep = _exp("exp-1"), _exp("exp-9")
    new = _exp("exp-1", title="corrected")
    res = _audit_driver_ledger(tmp_path, monkeypatch, EXP, [old, keep], [new, keep],
                               [old, keep], [new, keep])
    assert (res["verdict"], res["regression_count"]) == ("CLEAN", 0)


def test_two_edits_and_the_base_copy_coming_back_is_a_reverted_edit(tmp_path, monkeypatch):
    """Both sides edited, and the base's copy is the one thing the driver can never pick."""
    old = _exp("exp-1")
    a, b = _exp("exp-1", title="edit a"), _exp("exp-1", title="edit b")
    res = _audit_driver_ledger(tmp_path, monkeypatch, EXP, [old], [a], [b], [old])
    assert (res["verdict"], res["regression_count"]) == ("LOSS", 1)
    assert res["regressions"][0]["edited_by"] == "both"


def test_two_edits_and_the_merge_keeping_one_of_them_is_clean(tmp_path, monkeypatch):
    old = _exp("exp-1")
    a, b = _exp("exp-1", title="edit a"), _exp("exp-1", title="edit b")
    res = _audit_driver_ledger(tmp_path, monkeypatch, EXP, [old], [a], [b], [b])
    assert (res["verdict"], res["regression_count"]) == ("CLEAN", 0)


def test_a_difference_in_retrieval_stats_alone_is_not_a_reverted_edit(tmp_path, monkeypatch):
    """The driver merges that counter per field; every reader bumps it, so reading it as an edit
    would flag nearly every merge. The pair is the first test above, whose edit carries a counter
    bump AND a title change."""
    old = _exp("exp-1")
    bumped = _exp("exp-1", retrieval_stats={"retrieval_count": 7})
    res = _audit_driver_ledger(tmp_path, monkeypatch, EXP, [old], [old], [bumped], [old])
    assert (res["verdict"], res["regression_count"]) == ("CLEAN", 0)


def test_a_record_the_other_side_deleted_is_a_peer_deletion_not_loss(tmp_path, monkeypatch):
    """The driver applies a delete the other side made, so the post-state lacks the record on
    purpose. Counted, never LOSS: a LOSS here stops a worker-ref drain."""
    e1, e2 = _exp("exp-1"), _exp("exp-2")
    res = _audit_driver_ledger(tmp_path, monkeypatch, EXP, [e1, e2], [e1, e2], [e1], [e1])
    assert (res["verdict"], res["alarm_count"], res["peer_deleted_count"]) == ("CLEAN", 0, 1)
    assert res["peer_deleted"] == [{"id": "exp-2"}] and res["mode"] == "three-way-by-record"


def test_a_record_the_merge_dropped_that_nobody_deleted_is_loss(tmp_path, monkeypatch):
    """The pair of the test above: the other side still holds the record, so the merge lost it."""
    e1, e2 = _exp("exp-1"), _exp("exp-2")
    res = _audit_driver_ledger(tmp_path, monkeypatch, EXP, [e1, e2], [e1, e2], [e1, e2], [e1])
    assert (res["verdict"], res["alarm_count"], res["peer_deleted_count"]) == ("LOSS", 1, 0)
    assert [a["id"] for a in res["alarm_ids"]] == ["exp-2"]


def test_a_record_ours_added_that_vanished_is_loss_though_theirs_never_held_it(tmp_path, monkeypatch):
    """Absent from theirs is not enough for a deletion: the base must have held it, or it was an
    ADD on our side and the merge dropped it."""
    e1, e3 = _exp("exp-1"), _exp("exp-3")
    res = _audit_driver_ledger(tmp_path, monkeypatch, EXP, [e1], [e1, e3], [e1], [e1])
    assert (res["verdict"], res["alarm_count"], res["peer_deleted_count"]) == ("LOSS", 1, 0)
    assert [a["id"] for a in res["alarm_ids"]] == ["exp-3"]


def test_a_journal_the_other_side_rotated_is_not_loss(tmp_path, monkeypatch):
    """Journal rows carry no id, so they are keyed by content: the rotation removed two rows,
    ours appended a fourth, and the merge applied both."""
    r1, r2, r3, r4 = _row(1), _row(2), _row(3), _row(4)
    res = _audit_driver_ledger(tmp_path, monkeypatch, JRN, [r1, r2, r3], [r1, r2, r3, r4],
                               [r3], [r3, r4])
    assert (res["verdict"], res["alarm_count"], res["peer_deleted_count"]) == ("CLEAN", 0, 2)


def test_journal_rows_the_merge_dropped_that_nobody_rotated_are_loss(tmp_path, monkeypatch):
    r1, r2, r3, r4 = _row(1), _row(2), _row(3), _row(4)
    res = _audit_driver_ledger(tmp_path, monkeypatch, JRN, [r1, r2, r3], [r1, r2, r3, r4],
                               [r1, r2, r3], [r3, r4])
    assert (res["verdict"], res["alarm_count"], res["peer_deleted_count"]) == ("LOSS", 2, 0)


def test_an_experience_record_moved_to_the_archive_is_not_loss(tmp_path, monkeypatch):
    commit = _repo(tmp_path, monkeypatch)
    e1, e2 = _exp("exp-1"), _exp("exp-2")
    pre = commit(EXP, _jsonl(e1, e2))
    commit(EXP, _jsonl(e2))
    post = commit(EXPA, _jsonl(e1))
    res = mra.audit_store(pre, EXP, mra.DRIVER_HANDLER, post)
    assert (res["verdict"], res["alarm_count"], res["archived"]) == ("CLEAN", 0, 1)
    assert res["mode"].startswith("pre-state only")


def test_an_experience_record_in_neither_the_live_store_nor_the_archive_is_loss(tmp_path, monkeypatch):
    """The pair of the test above, with no merge to read: every absent record is reported."""
    commit = _repo(tmp_path, monkeypatch)
    e1, e2 = _exp("exp-1"), _exp("exp-2")
    pre = commit(EXP, _jsonl(e1, e2))
    post = commit(EXP, _jsonl(e2))
    res = mra.audit_store(pre, EXP, mra.DRIVER_HANDLER, post)
    assert (res["verdict"], res["alarm_count"], res["archived"]) == ("LOSS", 1, 0)
    assert [a["id"] for a in res["alarm_ids"]] == ["exp-1"]


def test_the_cli_exits_1_on_a_reverted_experience_edit(tmp_path, monkeypatch, capsys):
    """End to end through main(): the ledger is found by basename and audited by the driver's rule,
    and the scope names the driver ledgers so a reader can see they were looked at."""
    old, keep = _exp("exp-1"), _exp("exp-9")
    new = _exp("exp-1", title="corrected")
    pre, post = _three_way(tmp_path, monkeypatch, EXP, _jsonl(old, keep), _jsonl(old, keep),
                           _jsonl(new, keep), _jsonl(old, keep))
    rc = mra.main([pre, "--post", post, "--json"])
    payload = json.loads(capsys.readouterr().out)
    (store,) = [s for s in payload["stores"] if s["path"] == EXP]
    assert rc == mra.RC_LOSS
    assert payload["scope"]["driver_dispatched"] == ["experience-archive.jsonl",
                                                     "experience.jsonl", "journal.jsonl"]
    assert (store["verdict"], store["regression_count"]) == ("LOSS", 1)


def test_the_cli_text_counts_a_peer_deletion_without_calling_it_loss(tmp_path, monkeypatch, capsys):
    e1, e2 = _exp("exp-1"), _exp("exp-2")
    pre, post = _three_way(tmp_path, monkeypatch, EXP, _jsonl(e1, e2), _jsonl(e1, e2),
                           _jsonl(e1), _jsonl(e1))
    rc = mra.main([pre, "--post", post])
    out = capsys.readouterr().out
    assert rc == mra.RC_OK
    assert "PEER-DELETED 1" in out and "NOTHING LOST" in out and "GENUINE LOSS" not in out
