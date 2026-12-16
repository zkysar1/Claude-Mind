"""Tests for goal-owner-census.py (gap-132, ): the component-owner census.

WHAT THEY PIN. The census exists because "who already owns X?" is answered by
whichever query the filer writes, and each way of writing it is too narrow:
one spelling of a symbol, title only, and (gap-132's third encounter, echo
2026-10-19, g-375-20 i296) a CONFLICT between two parties that has no symbol, where
the owner pairs ONE party with something else and surfaced only on a mechanism-word
search with the other party dropped. Plus the duplication gate's neighbour list,
which names ids without saying which of them share the subject.

guard-4166 shapes this file: a fix whose effect is that something STOPS BEING MISSED
needs a control that does not flip. Every "finds the owner" assertion is paired with
a "does not" assertion on the SAME corpus, so an implementation that returned every
goal as an owner would fail here rather than pass.
"""

import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_spec = importlib.util.spec_from_file_location(
    "goal_owner_census", CORE_SCRIPTS / "goal-owner-census.py")
goc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(goc)


def goal(gid, title, status="pending", description="", progress_note="",
         outcome_note="", **extra):
    rec = {"id": gid, "goal_id": gid, "status": status, "title": title,
           "description": description, "progress_note": progress_note,
           "outcome_note": outcome_note, "source": "world",
           "last_modified": "2026-10-19T10:00:00"}
    rec.update(extra)
    return rec


def groups_for(*symbols):
    return goc.build_groups(list(symbols), [])


# ── spelling variants ───────────────────────────────────────────────────────

def test_variants_cover_kebab_snake_spaced_and_joined():
    assert goc.spelling_variants("widget-sync-gate") == [
        "widget-sync-gate", "widget_sync_gate", "widget sync gate",
        "widgetsyncgate"]


def test_variants_strip_extension_edge_underscore_and_path():
    got = goc.spelling_variants("_widget_stamp.py")
    for expected in ("_widget_stamp.py", "_widget_stamp", "widget_stamp",
                     "widget-stamp", "widget stamp", "widgetstamp"):
        assert expected in got, got
    path = goc.spelling_variants("core/scripts/retry-gate.py")
    for expected in ("core/scripts/retry-gate.py", "retry-gate.py",
                     "retry-gate", "retry_gate"):
        assert expected in path, path


def test_single_word_symbol_is_never_reduced_to_the_bare_word():
    """A bare "paths" would name half the queue; the stem keeps its underscore."""
    got = goc.spelling_variants("_paths.sh")
    assert got == ["_paths.sh", "_paths"], got
    assert "paths" not in got


def test_camel_case_splits_into_words_without_repeating_itself():
    got = goc.spelling_variants("pickWidgetNearby")
    assert "pick-widget-nearby" in got and "pick_widget_nearby" in got, got
    # the joined form IS the verbatim one once matching ignores case
    assert [v for v in got if v.lower() == "pickwidgetnearby"] == ["pickWidgetNearby"]


def test_flag_symbol_keeps_its_dashes_and_adds_the_bare_forms():
    got = goc.spelling_variants("--no-push")
    assert got[0] == "--no-push"
    assert "no-push" in got and "no_push" in got, got


def test_values_under_the_floor_are_refused_not_dropped():
    with pytest.raises(ValueError):
        goc.build_groups(["abc"], [])
    with pytest.raises(ValueError) as exc:
        goc.build_groups([], ["precedence|ab"])
    assert "ab" in str(exc.value)
    with pytest.raises(ValueError):
        goc.build_groups([], ["|"])


def test_words_alternates_are_literal_and_not_expanded():
    (group,) = goc.build_groups([], ["hoist|index 0|Hoist"])
    assert group["needles"] == ["hoist", "index 0"], group


# ── counting ────────────────────────────────────────────────────────────────

def test_counts_are_per_field_and_ignore_case():
    pool = [goal("g-1-1", "Widget-Sync-Gate fails",
                 description="widget_sync_gate and widget sync gate",
                 progress_note="WIDGET-SYNC-GATE x2 widget-sync-gate")]
    (row,) = goc.census(pool, groups_for("widget-sync-gate"))["owners"]
    assert row["counts"] == [{"title": 1, "description": 2,
                              "progress_note": 2, "outcome_note": 0}], row


def test_one_mention_is_counted_once_across_overlapping_spellings():
    """"_widget_stamp.py" contains "widget_stamp"; two needles, one mention."""
    pool = [goal("g-1-1", "x", description="see _widget_stamp.py for the stamp")]
    (row,) = goc.census(pool, groups_for("_widget_stamp.py"))["owners"]
    assert row["counts"][0]["description"] == 1, row


def test_a_spelling_only_some_owners_use_is_counted_and_pooled():
    """The reason to query every spelling: a kebab-only query misses g-1-3."""
    pool = [goal("g-1-1", "widget-sync-gate drift"),
            goal("g-1-2", "widget-sync-gate again"),
            goal("g-1-3", "tune the gate", description="widget_sync_gate only"),
            goal("g-1-4", "unrelated thing", description="nothing here")]
    res = goc.census(pool, groups_for("widget-sync-gate"))
    (group,) = res["groups"]
    assert group["goals"] == 3
    assert group["per_needle"]["widget-sync-gate"] == 2
    assert group["per_needle"]["widget_sync_gate"] == 1
    assert [r["id"] for r in res["owners"]] == ["g-1-1", "g-1-2", "g-1-3"]
    assert "g-1-4" not in [r["id"] for r in res["owners"]]      # the control


def test_owners_rank_open_before_closed_then_title_hits():
    pool = [goal("g-1-1", "widget-sync-gate shipped", status="completed"),
            goal("g-1-2", "x", description="widget-sync-gate named in the body"),
            goal("g-1-3", "widget-sync-gate fix"),
            goal("g-1-4", "other", status="completed",
                 outcome_note="no mention here")]
    res = goc.census(pool, groups_for("widget-sync-gate"))
    assert [r["id"] for r in res["owners"]] == ["g-1-3", "g-1-2", "g-1-1"]
    assert res["groups"][0]["by_status"] == {"pending": 2, "completed": 1}
    assert [r["open"] for r in res["owners"]] == [True, True, False]


# ── addition 1: a conflict between two parties ──────────────────────────────

def _lane_pool():
    """The i296 shape. The owner names BOTH parties and neither in its title; three
    goals name only the first party, and two of those do so in their TITLE, which is
    what a one-party, title-first query ranks highest."""
    return [
        goal("g-9-1", "Investigate: two floors disagree",
             description="the hoist to index 0 collides with the focus floor",
             progress_note="precedence between the two is undefined"),
        goal("g-9-2", "Fix: hoist the drain pick to index 0"),
        goal("g-9-3", "Idea: hoist logic uses ranked[0]"),
        goal("g-9-4", "Maintain: top pick report", description="hoist counts"),
        goal("g-9-5", "Investigate: file collision on shared path",
             description="a collision, nothing to do with ranking"),
        goal("g-9-6", "Unrelated housekeeping"),
    ]


def test_conflict_census_reports_each_party_and_ranks_the_pair_first():
    groups = goc.build_groups([], ["hoist|index 0|ranked[0]|top pick",
                                   "precedence|collid|collision"])
    res = goc.census(_lane_pool(), groups)
    first, second = res["groups"]
    assert first["goals"] == 4          # party A with anything
    assert second["goals"] == 2         # party B with anything
    assert res["hit_counts"] == {2: 1, 1: 4}
    assert res["owners"][0]["id"] == "g-9-1", res["owners"][0]   # both parties
    assert res["owners"][0]["groups_hit"] == 2
    assert "g-9-6" not in [r["id"] for r in res["owners"]]       # the control


def test_a_one_party_search_would_have_ranked_the_owner_below_title_hits():
    """Pins WHY the pair outranks title hits: with one group, g-9-1 (no title hit)
    sorts after the goals that put the party in their title."""
    one = goc.build_groups([], ["hoist|index 0|ranked[0]|top pick"])
    ids = [r["id"] for r in goc.census(_lane_pool(), one)["owners"]]
    assert ids.index("g-9-1") > ids.index("g-9-2"), ids


# ── addition 2: the gate's neighbour list ───────────────────────────────────

def test_neighbour_counts_rule_a_list_in_or_out_and_keep_the_missing():
    pool = [goal("g-5-1", "gate refusal text", description="widget-sync-gate drift"),
            goal("g-5-2", "shares a path only", description="core/scripts/x.py")]
    res = goc.census(pool, groups_for("widget-sync-gate"),
                     ["g-5-2", "g-5-1", "g-5-9"])
    by_id = {r["id"]: r for r in res["neighbours"]}
    assert [r["id"] for r in res["neighbours"]] == ["g-5-2", "g-5-1", "g-5-9"]
    assert by_id["g-5-1"]["groups_hit"] == 1          # ruled IN
    assert by_id["g-5-2"]["groups_hit"] == 0          # ruled OUT, still listed
    assert by_id["g-5-9"]["missing"] and not by_id["g-5-9"]["unverified"]


def test_render_marks_ruled_out_missing_and_unverified_neighbours():
    pool = [goal("g-5-1", "t", description="widget-sync-gate"), goal("g-5-2", "t")]
    res = goc.census(pool, groups_for("widget-sync-gate"),
                     ["g-5-1", "g-5-2", "g-5-8", "g-5-9"], unverified=["g-5-9"])
    text = goc.render(res, ["CENSUS"])
    line = {gid: next(l for l in text.splitlines() if l.strip().startswith(gid))
            for gid in ("g-5-1", "g-5-2", "g-5-8", "g-5-9")}
    assert "<- ZERO" in line["g-5-2"] and "<- ZERO" not in line["g-5-1"]
    assert "MISSING from the pool" in line["g-5-8"]
    assert "UNVERIFIED" in line["g-5-9"]
    assert "naming no group: 1 of 2 found" in text and "missing: 2" in text


def test_parse_ids_takes_every_goal_id_once_in_order():
    assert goc.parse_ids("g-1-1, g-2-22 and msg-2026-1, g-1-1; g-3-3") == [
        "g-1-1", "g-2-22", "g-3-3"]
    assert goc.parse_ids("") == []


# ── an empty census must say what it did not search ─────────────────────────

def test_zero_hits_is_reported_as_not_the_same_as_no_owner():
    pool = [goal("g-1-1", "widget-sync-gate drift")]
    found = goc.render(goc.census(pool, groups_for("widget-sync-gate")), ["S"])
    empty = goc.render(goc.census(pool, groups_for("zzqqxvv7-alien")), ["S"])
    assert "NO GOAL IN SCOPE" not in found                     # the control
    assert "NO GOAL IN SCOPE NAMES THIS" in empty
    assert "not 'no owner'" in empty


def test_limit_clips_rows_but_never_the_counts():
    pool = [goal("g-1-%d" % i, "widget-sync-gate %d" % i) for i in range(5)]
    res = goc.census(pool, groups_for("widget-sync-gate"))
    text = goc.render(res, ["S"], limit=2)
    assert "5 goal(s) name a group" in text and "showing 2" in text
    assert "3 more owner(s) not printed (--limit 2)" in text
    assert sum(1 for l in text.splitlines() if l.startswith(" g-1-")) == 2


# ── fetching ────────────────────────────────────────────────────────────────

class FakeRunner:
    """Stands in for aspirations-query.sh. `answers` maps (flag, needle) to a goal
    list; a tuple (rc, text) replaces the list to simulate a failure."""

    def __init__(self, answers):
        self.answers, self.calls, self.kwargs = answers, [], []

    def __call__(self, *query_args, **kwargs):
        self.calls.append(query_args)
        self.kwargs.append(kwargs)
        answer = self.answers.get(query_args[:2] if query_args[0] != "--goal-field"
                                  else ("--goal-field", query_args[2]), [])
        if isinstance(answer, tuple):
            rc, text = answer
            return rc, "" if rc else text, text if rc else ""
        return 0, json.dumps(answer), ""


def test_fetch_asks_title_and_description_once_per_spelling_and_dedupes():
    owner = goal("g-1-1", "widget-sync-gate drift", description="widget_sync_gate")
    runner = FakeRunner({("--title-contains", "widget-sync-gate"): [owner],
                         ("--description-contains", "widget-sync-gate"): [owner],
                         ("--description-contains", "widget_sync_gate"): [owner]})
    pool, report = goc.fetch_pool(groups_for("widget-sync-gate"), run=runner)
    assert len(runner.calls) == 2 * 4 == report["queries"]       # 4 spellings
    assert {c[0] for c in runner.calls} == {"--title-contains",
                                            "--description-contains"}
    assert [g["id"] for g in pool] == ["g-1-1"]                  # one goal, three hits
    assert report["failed"] == [] and report["unverified_ids"] == []


def test_fetch_strips_a_leading_dash_for_the_query_only():
    runner = FakeRunner({})
    goc.fetch_pool(groups_for("--no-push"), run=runner)
    queried = {c[1] for c in runner.calls}
    assert "--no-push" not in queried and "no-push" in queried, queried


def test_a_failed_query_is_reported_and_never_read_as_zero():
    owner = goal("g-1-1", "widget-sync-gate drift")
    runner = FakeRunner({("--title-contains", "widget-sync-gate"): [owner],
                         ("--description-contains", "widget-sync-gate"):
                             (1, "daemon unreachable")})
    pool, report = goc.fetch_pool(groups_for("widget-sync-gate"), run=runner)
    assert [g["id"] for g in pool] == ["g-1-1"]          # the good query still counts
    (reason,) = report["failed"]
    assert "--description-contains widget-sync-gate" in reason
    assert "daemon unreachable" in reason


def test_output_that_is_not_a_goal_list_is_a_failure():
    runner = FakeRunner({("--title-contains", "widget-sync-gate"):
                         (0, json.dumps({"error": "x"}))})
    _, report = goc.fetch_pool(groups_for("widget-sync-gate"), run=runner)
    assert len(report["failed"]) == 1, report


def test_ids_are_fetched_by_id_only_when_the_pool_lacks_them():
    owner = goal("g-1-1", "widget-sync-gate drift")
    neighbour = goal("g-2-2", "shares a path only")
    runner = FakeRunner({("--title-contains", "widget-sync-gate"): [owner],
                         ("--goal-field", "g-2-2"): [neighbour],
                         ("--goal-field", "g-3-3"): (1, "not a verified absence")})
    pool, report = goc.fetch_pool(groups_for("widget-sync-gate"),
                                  ["g-1-1", "g-2-2", "g-3-3"], run=runner)
    by_id_calls = [c for c in runner.calls if c[0] == "--goal-field"]
    assert [c[2] for c in by_id_calls] == ["g-2-2", "g-3-3"]     # g-1-1 was pooled
    assert {g["id"] for g in pool} == {"g-1-1", "g-2-2"}
    assert report["unverified_ids"] == ["g-3-3"]


def test_a_call_bash_cmd_refuses_is_a_failed_query_not_a_crash(monkeypatch):
    def refuse(*_args):
        raise ValueError("bash_cmd: these arguments make a command line too long")

    monkeypatch.setattr(goc, "bash_cmd", refuse)
    rc, out, err = goc._run_query("--title-contains", "a")
    assert rc is None and out == "" and "ValueError" in err, (rc, err)


# ── the command line ────────────────────────────────────────────────────────

def _write_corpus(tmp_path, goals):
    path = tmp_path / "corpus.json"
    path.write_text(json.dumps(goals), encoding="utf-8")
    return str(path)


def test_main_prints_every_count_before_the_first_owner_row(tmp_path, capsys):
    corpus = _write_corpus(tmp_path, [
        goal("g-1-1", "widget-sync-gate drift"),
        goal("g-1-2", "unrelated", description="widget_sync_gate noted"),
        goal("g-1-3", "unrelated housekeeping")])
    rc = goc.main(["--symbol", "widget-sync-gate", "--corpus", corpus])
    out = capsys.readouterr().out
    assert rc == 0
    assert out.index("GROUP 1") < out.index("OWNERS") < out.index("g-1-1")
    assert "goals naming each spelling: widget-sync-gate=1  widget_sync_gate=1" in out
    assert "g-1-3" not in out                                    # the control
    assert "pool=3 goal(s) from the supplied corpus" in out


def test_main_reads_the_corpus_from_stdin(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(
        {"goals": [goal("g-1-1", "widget-sync-gate drift")]})))
    assert goc.main(["--symbol", "widget-sync-gate", "--corpus", "-"]) == 0
    assert "g-1-1" in capsys.readouterr().out


@pytest.mark.parametrize("argv", [
    [],                                              # no group at all
    ["--symbol", "abc"],                             # under the floor
    ["--words", "ok word|ab"],                       # one short alternate
    ["--symbol", "widget-sync-gate", "--corpus", "does-not-exist.json"],
])
def test_main_refuses_unusable_input_with_exit_2(argv, capsys):
    assert goc.main(argv) == 2
    assert capsys.readouterr().out == ""             # nothing reads as a result


def test_main_refuses_an_empty_corpus_rather_than_report_a_clean_census(tmp_path):
    corpus = _write_corpus(tmp_path, [])
    assert goc.main(["--symbol", "widget-sync-gate", "--corpus", corpus]) == 2


def test_main_exits_2_when_a_query_failed_but_still_prints_what_it_found(
        monkeypatch, capsys):
    pool = [goal("g-1-1", "widget-sync-gate drift")]
    monkeypatch.setattr(goc, "fetch_pool", lambda groups, ids, deep=False: (
        pool, {"queries": 2, "failed": ["--description-contains x: rc=1 boom"],
               "unverified_ids": []}))
    rc = goc.main(["--symbol", "widget-sync-gate"])
    out = capsys.readouterr().out
    assert rc == 2
    assert "1 query ok, 1 failed" in out and "INCOMPLETE" in out
    assert "g-1-1" in out


def test_main_prints_the_scope_it_cannot_see_on_every_run(monkeypatch, capsys):
    monkeypatch.setattr(goc, "fetch_pool", lambda groups, ids, deep=False: (
        [], {"queries": 2, "failed": [], "unverified_ids": []}))
    assert goc.main(["--symbol", "widget-sync-gate"]) == 0
    out = capsys.readouterr().out
    assert "ONLY in a note is outside the pool" in out
    assert "--deep" in out                       # the way past that blind spot
    assert "aspirations_eviction.age_days" in out
    assert "read_from" in out
    assert "NO GOAL IN SCOPE NAMES THIS" in out


# ── --deep: the whole live queue, every field ───────────────────────────────

def test_a_note_only_owner_is_found_when_every_goal_is_pooled():
    """gap-132's second encounter: title-only probes found none of six owners. A goal
    that names the symbol only in its outcome_note is an owner the default pass cannot
    pool; with every goal pooled it is counted, and an unrelated goal still is not."""
    pool = [goal("g-1-1", "Fix: retry loop", outcome_note="closed after widget-sync-gate was fixed"),
            goal("g-1-2", "Fix: unrelated", outcome_note="nothing to see")]
    (row,) = goc.census(pool, groups_for("widget-sync-gate"))["owners"]
    assert row["id"] == "g-1-1"
    assert row["counts"][0] == {"title": 0, "description": 0,
                                "progress_note": 0, "outcome_note": 1}


def test_deep_fetch_is_one_query_over_every_status_with_its_own_bound():
    owner = goal("g-1-1", "widget-sync-gate drift")
    runner = FakeRunner({("--goal-status", goc.ALL_STATUSES): [owner]})
    pool, report = goc.fetch_pool(groups_for("widget-sync-gate"), run=runner,
                                  deep=True)
    assert runner.calls == [("--goal-status", goc.ALL_STATUSES)]
    assert runner.kwargs == [{"timeout": goc.DEEP_TIMEOUT_SECONDS}]
    assert [g["id"] for g in pool] == ["g-1-1"] and report["failed"] == []
    # the control: the default pass asks per spelling and never for a status list
    shallow = FakeRunner({})
    goc.fetch_pool(groups_for("widget-sync-gate"), run=shallow)
    assert all(c[0] != "--goal-status" for c in shallow.calls)


def test_status_list_matches_the_endpoints_valid_statuses():
    """--deep names every status; a tenth status added to the endpoint would be a
    quiet blind spot. Pinned against the endpoint's own set, as the repo does for
    ABANDONED_STATUSES."""
    import re
    path = CORE_SCRIPTS.parents[1] / "mind_api" / "src" / "endpoints" / "aspirations_query.py"
    if not path.is_file():
        pytest.skip("no mind_api tree in this checkout")
    block = re.search(r"VALID_GOAL_STATUSES = \{(.*?)\n\}",
                      path.read_text(encoding="utf-8"), re.S).group(1)
    assert set(re.findall(r'"([a-z-]+)"', block)) == set(goc.ALL_STATUSES.split(","))


def test_main_deep_passes_the_flag_and_states_the_whole_queue_scope(
        monkeypatch, capsys):
    seen = {}

    def fake_fetch(groups, ids, deep=False):
        seen["deep"] = deep
        return [goal("g-1-1", "widget-sync-gate drift")], {
            "queries": 1, "failed": [], "unverified_ids": []}

    monkeypatch.setattr(goc, "fetch_pool", fake_fetch)
    assert goc.main(["--symbol", "widget-sync-gate", "--deep"]) == 0
    out = capsys.readouterr().out
    assert seen == {"deep": True}
    assert "the whole live queue was fetched" in out
    assert "ONLY in a note is outside the pool" not in out       # the control


def test_main_refuses_deep_together_with_a_corpus(tmp_path, capsys):
    corpus = _write_corpus(tmp_path, [goal("g-1-1", "widget-sync-gate drift")])
    assert goc.main(["--symbol", "widget-sync-gate", "--deep",
                     "--corpus", corpus]) == 2
    assert capsys.readouterr().out == ""
