"""Tests for displaced-id-ratchet.py (): metric, verdicts, cache behaviour."""
import importlib.util
import json
import os
import pathlib
import sys
import time

import pytest
import yaml

_SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "displaced-id-ratchet.py"


def _load(tmp_path, monkeypatch):
    monkeypatch.setenv("DISPLACED_ID_CACHE_DIR", str(tmp_path))
    spec = importlib.util.spec_from_file_location("displaced_id_ratchet_t", _SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _reading(unrelated, dangling_olds=(), control=7):
    """An audit reading whose `unrelated` citations all lie in the one event's window."""
    ev = [{"cls": "DANGLING", "old": o} for o in dangling_olds]
    ev.append({"cls": "UNRELATED", "old": "guard-9",
               "window_where": ["records:guardrails.jsonl(%d)" % unrelated] if unrelated else []})
    return {"control_hits": control, "events": ev,
            "citations_by_cls": {"UNRELATED": unrelated, "DANGLING": len(dangling_olds)}}


def test_known_lost_dangling_is_not_drift(tmp_path, monkeypatch):
    m = _load(tmp_path, monkeypatch)
    cur = m.measure(_reading(100, ["guard-1674", "guard-1861", "guard-1861"]))
    assert cur["total"] == 100
    assert cur["breakdown"]["known_lost_dangling"] == 2
    assert cur["new_dangling_ids"] == []


def test_new_dangling_id_adds_to_drift(tmp_path, monkeypatch):
    m = _load(tmp_path, monkeypatch)
    cur = m.measure(_reading(100, ["guard-1674", "guard-4242"]))
    assert cur["total"] == 101
    assert cur["new_dangling_ids"] == ["guard-4242"]


def test_verdicts_never_raise_the_baseline(tmp_path, monkeypatch):
    m = _load(tmp_path, monkeypatch)
    assert m.verdict_for(None, 50) == ("seeded", 50)
    assert m.verdict_for(50, 51) == ("regressed", 50)
    assert m.verdict_for(50, 49) == ("ratcheted", 49)
    assert m.verdict_for(50, 50) == ("stable", 50)


def test_no_cache_reads_skipped_and_starts_one_refresh(tmp_path, monkeypatch, capsys):
    m = _load(tmp_path, monkeypatch)
    started = []
    monkeypatch.setattr(m, "start_refresh", lambda *a, **k: started.append(1) or True)
    monkeypatch.setattr(sys, "argv", ["x", "--dry-run"])
    assert m.main() == 0
    out = capsys.readouterr().out
    assert "SKIPPED" in out and started == [1]


def test_stale_cache_still_reports_and_refreshes(tmp_path, monkeypatch, capsys):
    m = _load(tmp_path, monkeypatch)
    m.CACHE.write_text(json.dumps(_reading(10)))
    old = time.time() - 30 * 3600
    os.utime(m.CACHE, (old, old))
    started = []
    monkeypatch.setattr(m, "start_refresh", lambda *a, **k: started.append(1) or True)
    monkeypatch.setattr(sys, "argv", ["x", "--dry-run"])
    assert m.main() == 0
    out = capsys.readouterr().out
    assert "drift 10" in out and "refresh started" in out and started == [1]


def test_fresh_cache_starts_no_refresh(tmp_path, monkeypatch, capsys):
    m = _load(tmp_path, monkeypatch)
    m.CACHE.write_text(json.dumps(_reading(10)))
    started = []
    monkeypatch.setattr(m, "start_refresh", lambda *a, **k: started.append(1) or True)
    monkeypatch.setattr(sys, "argv", ["x", "--dry-run"])
    assert m.main() == 0
    assert started == []


def test_zero_control_reading_is_an_error_not_a_clean(tmp_path, monkeypatch, capsys):
    m = _load(tmp_path, monkeypatch)
    m.CACHE.write_text(json.dumps(_reading(0, control=0)))
    monkeypatch.setattr(m, "start_refresh", lambda *a, **k: False)
    monkeypatch.setattr(sys, "argv", ["x", "--dry-run"])
    assert m.main() == 2
    assert "ERROR" in capsys.readouterr().out


def test_live_lock_blocks_a_second_refresh(tmp_path, monkeypatch):
    m = _load(tmp_path, monkeypatch)
    m.LOCK.write_text("1")
    assert m.start_refresh(m.CACHE, m.LOCK) is False


def _prime(m, monkeypatch, total, age_h=0.0, host="box-a"):
    """Put a cached reading of `total` (aged `age_h` hours) in place, point the lane at a tmp
    baselines file and make `host` this box. Nothing here touches the real baselines file."""
    monkeypatch.setenv("HOSTNAME", host)
    monkeypatch.setattr(m, "BASELINES_PATH", m.CACHE.parent / "audit-baselines.yaml")
    monkeypatch.setattr(m, "start_refresh", lambda *a, **k: False)
    m.CACHE.write_text(json.dumps(_reading(total)))
    if age_h:
        then = time.time() - age_h * 3600
        os.utime(m.CACHE, (then, then))


def test_a_row_names_the_box_and_the_age_of_the_reading_it_rests_on(tmp_path, monkeypatch, capsys):
    m = _load(tmp_path, monkeypatch)
    _prime(m, monkeypatch, 1133, age_h=3.0)
    monkeypatch.setattr(sys, "argv", ["x"])
    assert m.main() == 0
    capsys.readouterr()
    entry = yaml.safe_load(m.BASELINES_PATH.read_text(encoding="utf-8"))[m.KEY]
    row = entry["history"][-1]
    assert row["hostname"] == "box-a"
    assert row["reading_age_h"] == pytest.approx(3.0, abs=0.05)
    assert row["drift_total"] == 1133 and row["breakdown"]["window_citations"] == 1133
    # both new fields sit inside the row: nothing was added beside `baseline`
    assert set(entry) == {"baseline", "last_recorded", "last_verdict", "history"}


def test_dry_run_compares_with_this_boxs_own_last_row_and_writes_nothing(tmp_path, monkeypatch, capsys):
    m = _load(tmp_path, monkeypatch)
    _prime(m, monkeypatch, 1135)
    rows = [{"recorded_at": "2026-12-15T20:00:00", "drift_total": 1133, "verdict": "regressed",
             "hostname": "box-a"},
            {"recorded_at": "2026-12-15T21:00:00", "drift_total": 1141, "verdict": "regressed",
             "hostname": "box-b"}]
    m.BASELINES_PATH.write_text(yaml.safe_dump({m.KEY: {"baseline": 1129, "history": rows}}),
                                encoding="utf-8")
    before = m.BASELINES_PATH.read_bytes()
    monkeypatch.setattr(sys, "argv", ["x", "--dry-run", "--json"])
    assert m.main() == 0
    since = json.loads(capsys.readouterr().out)["since_last_reading"]
    # the newer 1141 belongs to another box's population, so it is not a reading of this one
    assert (since["state"], since["previous"], since["delta"]) == ("worsened", 1133, 2)
    assert m.BASELINES_PATH.read_bytes() == before


def test_the_text_output_says_how_this_box_moved(tmp_path, monkeypatch, capsys):
    m = _load(tmp_path, monkeypatch)
    _prime(m, monkeypatch, 1133)
    monkeypatch.setattr(sys, "argv", ["x"])
    assert m.main() == 0
    assert "no earlier reading from this box (box-a)" in capsys.readouterr().out
    assert m.main() == 0
    assert "unchanged since" in capsys.readouterr().out


_SHARED = [("records:reasoning-bank.jsonl", 9), ("records:guardrails.jsonl", 2),
           ("records:coordination.jsonl", 1), ("records:pipeline.jsonl", 3)]
_LOCAL = [("records:coordination-2026-11-15.jsonl", 8), ("records:findings-2026-12-01.jsonl", 3)]


def _cited_in(cells):
    """An audit reading whose one UNRELATED event is cited in its window at `cells`."""
    n = sum(c for _, c in cells)
    sites = ["%s(%d)" % cell for cell in cells]
    return {"control_hits": 7, "citations_by_cls": {"UNRELATED": n},
            "events": [{"cls": "UNRELATED", "old": "guard-9", "citations": n,
                        "where": sites, "window_where": sites}]}


def test_citations_in_files_only_some_boxes_hold_are_left_out_of_the_floor(tmp_path, monkeypatch):
    m = _load(tmp_path, monkeypatch)
    cur = m.measure(_cited_in(_SHARED + _LOCAL))
    # record stores and the live board file count; a board date segment does not
    assert cur["total"] == 15
    assert cur["breakdown"]["window_citations"] == 15
    assert cur["breakdown"]["box_local_citations"] == 11


def _audit_reading(base, monkeypatch, capsys, retained):
    """What the audit itself reads from a hermetic world (guard-1220: the producer main(), never a
    hand-typed sample). `retained` adds what only some boxes hold: two board date segments and a
    leftover _tmp_ directory, each citing the one displaced id once."""
    spec = importlib.util.spec_from_file_location("dia_for_ratchet_%d" % id(base),
                                                  _SCRIPT.with_name("displaced-id-audit.py"))
    audit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(audit)
    world, meta, repo, agents = (base / n for n in ("world", "meta", "repo", "agents"))
    for d in (world / "knowledge", world / "board", meta, repo, agents):
        d.mkdir(parents=True)
    (world / "guardrails.jsonl").write_text(
        json.dumps({"id": "g-a", "rule": "the old apple rule", "created": "2026-01-01T00:00:00"}) + "\n"
        + json.dumps({"id": "g-b", "rule": "moved zebra migration note", "displaced_from": "g-a",
                      "created": "2026-01-02T00:00:00"}) + "\n", encoding="utf-8")
    (world / "knowledge" / "node.md").write_text("guard-321 is the control; g-a is cited here\n",
                                                 encoding="utf-8")
    post = json.dumps({"timestamp": "2026-01-02T05:00:00", "content": "see g-a"}) + "\n"   # in window
    (world / "board" / "coordination.jsonl").write_text(post, encoding="utf-8")
    if retained:
        (world / "board" / "coordination-2026-11-15.jsonl").write_text(post, encoding="utf-8")
        (world / "board" / "findings-2026-11-16.jsonl").write_text(post, encoding="utf-8")
        stray = repo / "core" / "scripts" / "tests" / "_tmp_gate_test" / "tmp1" / "repo" / "core" / "scripts"
        stray.mkdir(parents=True)
        (stray / "_paths.sh").write_text("# g-a\n", encoding="utf-8")
    monkeypatch.setattr(audit, "_roots", lambda: (world, meta, repo, agents))
    monkeypatch.setattr(sys, "argv", ["displaced-id-audit.py", "--json"])
    audit.main()
    return json.loads(capsys.readouterr().out)


def test_two_boxes_that_differ_only_in_what_they_retain_read_the_same_floor(tmp_path, monkeypatch, capsys):
    m = _load(tmp_path, monkeypatch)
    pruned = _audit_reading(tmp_path / "pruned", monkeypatch, capsys, retained=False)
    kept = _audit_reading(tmp_path / "kept", monkeypatch, capsys, retained=True)
    # the audit itself sees the three extra citations (the positive control: the difference is real) ...
    assert kept["citations_by_cls"]["UNRELATED"] - pruned["citations_by_cls"]["UNRELATED"] == 3
    # ... and the floor does not
    a, b = m.measure(pruned), m.measure(kept)
    assert a["total"] == b["total"]
    assert (a["breakdown"]["box_local_citations"], b["breakdown"]["box_local_citations"]) == (0, 2)


def test_a_reading_whose_box_local_part_exceeds_its_total_is_unusable(tmp_path, monkeypatch, capsys):
    m = _load(tmp_path, monkeypatch)
    _prime(m, monkeypatch, 0)
    broken = _cited_in([("records:coordination-2026-11-15.jsonl", 8)])
    broken["citations_by_cls"]["UNRELATED"] = 5      # the where cells no longer sum to the total
    m.CACHE.write_text(json.dumps(broken))
    monkeypatch.setattr(sys, "argv", ["x", "--dry-run"])
    assert m.main() == 2
    assert "ERROR" in capsys.readouterr().out


def test_the_earlier_keys_floor_does_not_make_the_corrected_count_regress(tmp_path, monkeypatch, capsys):
    m = _load(tmp_path, monkeypatch)
    _prime(m, monkeypatch, 1133)
    m.BASELINES_PATH.write_text(yaml.safe_dump(
        {"displaced_id_stale_citations": {"baseline": 1129, "history": []}}), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["x"])
    assert m.main() == 0
    assert "SEEDED" in capsys.readouterr().out
    doc = yaml.safe_load(m.BASELINES_PATH.read_text(encoding="utf-8"))
    assert doc["displaced_id_stale_citations"]["baseline"] == 1129     # left as it was
    assert doc[m.KEY]["baseline"] == 1133


def test_a_planted_partial_reading_leaves_the_floor_unchanged(tmp_path, monkeypatch, capsys):
    """: a box that reads less of the corpus is reported and does not lower the floor, so
    a full box still reads STABLE after it. The planted reading is the one of 2026-12-23: 334
    unrelated citations and 15 new dangling ids against a floor of 1131."""
    m = _load(tmp_path, monkeypatch)
    _prime(m, monkeypatch, 1131)
    monkeypatch.setattr(sys, "argv", ["x"])
    assert m.main() == 0  # a full box seeds the floor
    capsys.readouterr()
    m.CACHE.write_text(json.dumps(_reading(334, ["guard-%d" % i for i in range(9000, 9015)])))
    assert m.main() == 0
    out = capsys.readouterr().out
    assert "[displaced-id-ratchet] HELD: drift 349" in out, out
    assert "floor left unchanged: 15 new dangling ids" in out, out
    entry = yaml.safe_load(m.BASELINES_PATH.read_text(encoding="utf-8"))[m.KEY]
    assert (entry["baseline"], entry["history"][-1]["verdict"]) == (1131, "held")
    m.CACHE.write_text(json.dumps(_reading(1131)))
    assert m.main() == 0
    assert "[displaced-id-ratchet] STABLE:" in capsys.readouterr().out


@pytest.mark.parametrize("prior,cur,new_dangling,expected", [
    (1131, 349, 0, ("held", 1131)),       # far below the floor with no dangling id at all
    (1131, 1017, 0, ("held", 1131)),      # just past the 10 percent line
    (1131, 1018, 0, ("ratcheted", 1018)),  # just inside it
    (35, 31, 0, ("ratcheted", 31)),       # a repair of four on a small floor ()
    (35, 24, 0, ("held", 35)),            # more than ten under and past the share
    (1131, 1130, 1, ("held", 1131)),      # a new dangling id alone holds any lower reading
    (1131, 1140, 1, ("regressed", 1131)),  # a rise is a rise on any box
    (None, 349, 15, ("held", None)),      # and a partial first reading seeds nothing
    (None, 1158, 0, ("seeded", 1158)),
])
def test_only_a_reading_that_holds_the_corpus_sets_or_lowers_the_floor(
        prior, cur, new_dangling, expected, tmp_path, monkeypatch):
    m = _load(tmp_path, monkeypatch)
    assert m.verdict_for(prior, cur, new_dangling) == expected


def test_the_text_line_says_how_many_box_local_citations_were_left_out(tmp_path, monkeypatch, capsys):
    m = _load(tmp_path, monkeypatch)
    _prime(m, monkeypatch, 0)
    m.CACHE.write_text(json.dumps(_cited_in(_SHARED + _LOCAL)))
    monkeypatch.setattr(sys, "argv", ["x", "--dry-run"])
    assert m.main() == 0
    assert "11 box-local citations not counted" in capsys.readouterr().out


# ---- : the window, the floor's cells ------------------------------------------------

def _collision(base, monkeypatch, capsys, posts):
    """What the audit reads from one collision: the occupant g-a (created 00:00) and the moved g-b
    (created 00:05, displaced_from g-a) in guardrails.jsonl, an undated tree node citing g-a, and
    a board post per (timestamp, text) in `posts`."""
    spec = importlib.util.spec_from_file_location("dia_for_collision_%d" % id(base),
                                                  _SCRIPT.with_name("displaced-id-audit.py"))
    audit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(audit)
    world, meta, repo, agents = (base / n for n in ("world", "meta", "repo", "agents"))
    for d in (world / "knowledge", world / "board", meta, repo, agents):
        d.mkdir(parents=True)
    (world / "guardrails.jsonl").write_text(
        json.dumps({"id": "g-a", "rule": "the old apple rule", "created": "2026-01-01T00:00:00"}) + "\n"
        + json.dumps({"id": "g-b", "rule": "moved zebra migration note", "displaced_from": "g-a",
                      "created": "2026-01-01T00:05:00"}) + "\n", encoding="utf-8")
    (world / "knowledge" / "node.md").write_text("g-a is cited here\n", encoding="utf-8")
    (world / "board" / "coordination.jsonl").write_text(
        "".join(json.dumps({"timestamp": t, "content": c}) + "\n" for t, c in posts), encoding="utf-8")
    monkeypatch.setattr(audit, "_roots", lambda: (world, meta, repo, agents))
    monkeypatch.setattr(sys, "argv", ["displaced-id-audit.py", "--json"])
    audit.main()
    return json.loads(capsys.readouterr().out)


def test_a_correct_citation_of_the_occupant_does_not_raise_the_total_and_a_stale_one_does(
        tmp_path, monkeypatch, capsys):
    m = _load(tmp_path, monkeypatch)
    stale = ("2026-01-01T02:00:00", "the zebra migration note is g-a")   # the moved record held g-a
    correct = ("2026-03-01T00:00:00", "the apple rule g-a still holds")  # written long after the move
    one = _collision(tmp_path / "one", monkeypatch, capsys, [stale])
    floor = m.measure(one)["total"]
    assert floor == 1   # the stale post: neither record's own id or tombstone, nor the undated node
    two = _collision(tmp_path / "two", monkeypatch, capsys, [stale, correct])
    # positive control: the audit sees the correct citation ...
    assert two["citations_by_cls"]["UNRELATED"] - one["citations_by_cls"]["UNRELATED"] == 1
    # ... and the total does not move
    assert m.measure(two)["total"] == floor
    again = ("2026-01-01T03:00:00", "g-a again")
    three = _collision(tmp_path / "three", monkeypatch, capsys, [stale, correct, again])
    assert m.measure(three)["total"] == floor + 1


def test_the_floor_row_carries_its_cells_and_a_rise_names_them(tmp_path, monkeypatch, capsys):
    m = _load(tmp_path, monkeypatch)
    _prime(m, monkeypatch, 0)
    m.CACHE.write_text(json.dumps(_cited_in([("records:guardrails.jsonl", 2), ("records:pipeline.jsonl", 1)])))
    monkeypatch.setattr(sys, "argv", ["x"])
    assert m.main() == 0
    capsys.readouterr()
    seeded = yaml.safe_load(m.BASELINES_PATH.read_text(encoding="utf-8"))[m.KEY]["history"][-1]
    assert seeded["inventory"] == {"guard-9|records:guardrails.jsonl": 2, "guard-9|records:pipeline.jsonl": 1}
    m.CACHE.write_text(json.dumps(_cited_in([("records:guardrails.jsonl", 3), ("records:coordination.jsonl", 2)])))
    assert m.main() == 0
    out = capsys.readouterr().out
    assert "REGRESSED: drift 5" in out, out
    assert ("added since the floor: guard-9|records:coordination.jsonl (+2), "
            "guard-9|records:guardrails.jsonl (+1)") in out, out
    assert "removed since the floor: guard-9|records:pipeline.jsonl (-1)" in out, out
    rows = yaml.safe_load(m.BASELINES_PATH.read_text(encoding="utf-8"))[m.KEY]["history"]
    assert "inventory" not in rows[-1]   # only a row that sets or lowers the floor carries cells


def test_the_row_holding_the_floors_cells_outlives_the_history_cap(tmp_path, monkeypatch, capsys):
    m = _load(tmp_path, monkeypatch)
    _prime(m, monkeypatch, 100)
    monkeypatch.setattr(sys, "argv", ["x"])
    assert m.main() == 0   # seeds the floor
    for total in range(101, 106 + m.HISTORY_CAP):
        m.CACHE.write_text(json.dumps(_reading(total)))
        assert m.main() == 0
    capsys.readouterr()
    history = yaml.safe_load(m.BASELINES_PATH.read_text(encoding="utf-8"))[m.KEY]["history"]
    assert len(history) == m.HISTORY_CAP
    assert m.floor_row(history, 100)["inventory"] == {"guard-9|records:guardrails.jsonl": 100}


def test_a_reading_without_window_cells_is_skipped_not_counted_as_zero(tmp_path, monkeypatch, capsys):
    m = _load(tmp_path, monkeypatch)
    _prime(m, monkeypatch, 0)
    old = _cited_in([("records:guardrails.jsonl", 3)])
    del old["events"][0]["window_where"]          # what an audit before  wrote
    m.CACHE.write_text(json.dumps(old))
    started = []
    monkeypatch.setattr(m, "start_refresh", lambda *a, **k: started.append(1) or True)
    monkeypatch.setattr(sys, "argv", ["x"])
    assert m.main() == 0
    assert "SKIPPED" in capsys.readouterr().out and started == [1]
    assert not m.BASELINES_PATH.exists()
