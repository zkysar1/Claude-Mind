"""Tests for contrastive-pair.py. Every reader is faked; no store is touched."""
import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "contrastive-pair.py"
_spec = importlib.util.spec_from_file_location("contrastive_pair", SCRIPT)
cp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cp)


def h(i, outcome, date, cat="infra", **kw):
    d = {"id": i, "outcome": outcome, "outcome_date": date, "formed_date": "2026-11-01",
         "category": cat, "abc_chain": {"antecedent": i}}
    d.update(kw)
    return d


class Fake:
    def __init__(self, resolved=(), archived=(), rb=(), fail=()):
        self.data = {"resolved": list(resolved), "archived": list(archived)}
        self.rb, self.fail = list(rb), set(fail)

    def __call__(self, script, *args):
        if script == "pipeline-read.sh" and args[0] == "--stage":
            if args[1] in self.fail:
                return 1, "", "daemon down"
            return 0, json.dumps(self.data[args[1]]), ""
        if script == "pipeline-read.sh" and args[0] == "--id":
            return 0, json.dumps({"error": "not_found"}), ""
        assert script == "reasoning-bank-read.sh" and args == ("--tag", "contrastive")
        return 0, json.dumps(self.rb), ""


def test_opposite_pair_across_both_stages():
    f = Fake(resolved=[h("me", "CONFIRMED", "2026-12-14")],
             archived=[h("old", "CORRECTED", "2026-10-01"), h("new", "CORRECTED", "2026-12-09"),
                       h("other-cat", "CORRECTED", "2026-12-13", cat="ui")])
    rc, out = cp.find(hypothesis="me", run=f)
    assert rc == 0 and out["verdict"] == "pair"
    assert (out["confirmed"]["id"], out["corrected"]["id"]) == ("me", "new")
    assert out["corrected"]["abc_chain"] == {"antecedent": "new"} and out["n_archived"] == 3
    assert cp.summary(out).startswith("pair: CONFIRMED me (2026-12-14) vs CORRECTED new (2026-12-09) in infra")


def test_the_archive_copy_wins_a_duplicate_id():
    f = Fake(resolved=[h("me", "CORRECTED", "2026-12-14"), h("dup", "CORRECTED", "2026-12-01")],
             archived=[h("dup", "CONFIRMED", "2026-12-01")])
    assert cp.find(hypothesis="me", run=f)[1]["confirmed"]["id"] == "dup"


def test_all_one_outcome_is_no_pair_and_unresolvable_is_never_a_side():
    f = Fake(resolved=[h("me", "CONFIRMED", "2026-12-14"), h("x", "UNRESOLVABLE", "2026-12-15"),
                       h("y", "EXPIRED", "2026-12-15")])
    rc, out = cp.find(hypothesis="me", run=f)
    assert out["verdict"] == "no_pair" and "CONFIRMED" in out["reason"] and out["n_in_category"] == 1
    rc, out = cp.find(hypothesis="x", run=f)
    assert out["verdict"] == "no_pair" and "never a side" in out["reason"]


def test_an_active_rb_entry_means_already_paired():
    rb = [{"id": "rb-9", "status": "retired", "confirmed_source": "me", "corrected_source": "k"},
          {"id": "rb-7", "status": "active", "confirmed_source": "me", "corrected_source": "k"}]
    f = Fake(resolved=[h("me", "CONFIRMED", "2026-12-14"), h("k", "CORRECTED", "2026-12-02")], rb=rb)
    rc, out = cp.find(hypothesis="me", run=f)
    assert out["verdict"] == "already_paired" and out["rb_id"] == "rb-7"


def test_category_mode_takes_the_newest_of_each():
    f = Fake(resolved=[h("a", "CONFIRMED", "2026-12-01"), h("b", "CONFIRMED", "2026-12-05"),
                       h("c", "CORRECTED", "2026-12-03")])
    rc, out = cp.find(category="infra", run=f)
    assert (out["confirmed"]["id"], out["corrected"]["id"]) == ("b", "c")


def test_an_unreadable_stage_gives_no_verdict():
    rc, out = cp.find(hypothesis="me", run=Fake(resolved=[h("me", "CONFIRMED", "2026-12-14")], fail={"archived"}))
    assert rc == 2 and "archived" in out["error"] and "verdict" not in out


def test_dict_shaped_reader_output_is_accepted():
    assert cp._rows(json.dumps({"records": [{"id": "a"}]})) == [{"id": "a"}]
    assert cp._rows("not json") is None


def test_a_census_entry_with_list_sources_does_not_crash_the_lookup():
    # a census entry holds a LIST of ids in each source field; a set literal over them raised TypeError
    rb = [{"id": "rb-c", "status": "active", "confirmed_source": ["a1", "a2"], "corrected_source": ["b1", "b2"]}]
    f = Fake(resolved=[h("me", "CONFIRMED", "2026-12-14"), h("k", "CORRECTED", "2026-12-02")], rb=rb)
    rc, out = cp.find(hypothesis="me", run=f)
    assert rc == 0 and out["verdict"] == "pair" and "rb_id" not in out


def test_a_census_entry_naming_both_ids_on_opposite_sides_means_already_paired():
    both = {"id": "rb-c", "status": "active", "confirmed_source": ["me", "a2"], "corrected_source": ["k", "b2"]}
    same_side = {"id": "rb-s", "status": "active", "confirmed_source": ["me", "k"], "corrected_source": ["b2"]}
    rows = [h("me", "CONFIRMED", "2026-12-14"), h("k", "CORRECTED", "2026-12-02")]
    assert cp.find(hypothesis="me", run=Fake(resolved=rows, rb=[same_side, both]))[1]["rb_id"] == "rb-c"
    assert cp.find(hypothesis="me", run=Fake(resolved=rows, rb=[same_side]))[1]["verdict"] == "pair"


def test_a_pair_entry_matches_in_either_orientation_and_a_missing_source_matches_nothing():
    rows = [h("me", "CONFIRMED", "2026-12-14"), h("k", "CORRECTED", "2026-12-02")]
    flipped = {"id": "rb-f", "status": "active", "confirmed_source": "k", "corrected_source": "me"}
    assert cp.already_paired("me", "k", run=Fake(resolved=rows, rb=[flipped])) == "rb-f"
    unset = {"id": "rb-u", "status": "active", "confirmed_source": None}
    assert cp.already_paired("me", "k", run=Fake(resolved=rows, rb=[unset])) is None
