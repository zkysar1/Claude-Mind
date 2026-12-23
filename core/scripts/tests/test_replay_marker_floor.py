"""replay-marker-floor.py: /replay Step 3's size-matched permutation floor in one call."""
import importlib.util
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("replay_marker_floor", HERE.parent / "replay-marker-floor.py")
rmf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rmf)

SKILL = HERE.parents[2] / ".claude" / "skills" / "replay" / "SKILL.md"


def _rec(i, title, outcome, **kw):
    r = {"id": "2026-11-%02d_hyp-%d" % (1 + i % 28, i), "title": title, "outcome": outcome}
    r.update(kw)
    return r


def _corpus(strong=True):
    """60 records: 12 'retry' titles (10 CORRECTED if strong), 48 others (8 CORRECTED)."""
    out = []
    for i in range(12):
        out.append(_rec(i, "retry budget holds %d" % i,
                        "CORRECTED" if (i < 10 if strong else i < 2) else "CONFIRMED"))
    for i in range(12, 60):
        out.append(_rec(i, "cache warm %s %d" % ("alpha" if i < 24 else "beta", i),
                        "CORRECTED" if i < 20 else "CONFIRMED"))
    return out


def _runner(resolved, archived=(), fail=None):
    def run(cmd):
        s = cmd[cmd.index("--stage") + 1]
        if s == fail:
            return 1, "", "daemon down"
        return 0, json.dumps(list(resolved if s == "resolved" else archived)), ""
    return run


def test_strong_marker_clears_the_floor_and_reruns_reproduce():
    a = rmf.floor(_corpus(), "retry", permutations=500, seed=3)
    b = rmf.floor(_corpus(), "retry", permutations=500, seed=3)
    assert a == b
    assert a["group_n"] == 12 and a["corpus"] == 60
    assert a["group_rate"] == round(100 * 10 / 12, 2)
    assert a["base_rate"] == 30.0
    assert a["delta_pp"] == round(100 * (10 / 12 - 8 / 48), 2)
    assert a["exceedance"] <= 0.05 and a["verdict"] == "ABOVE-FLOOR"
    assert a["perm_median_pp"] < a["perm_p95_pp"] < abs(a["delta_pp"])


def test_weak_marker_is_nothing_and_says_below_median():
    r = rmf.floor(_corpus(strong=False), "retry", permutations=500)
    assert r["verdict"] == "NOTHING" and r["exceedance"] > 0.05
    assert r["below_median"] is (abs(r["delta_pp"]) < r["perm_median_pp"])


def test_batch_is_dropped_from_both_arms():
    corpus = _corpus()
    batch = [corpus[0]["id"], corpus[1]["id"], corpus[30]["id"]]
    r = rmf.floor(corpus, "retry", batch_ids=batch, permutations=50)
    assert r["batch_removed"] == 3 and r["batch_hits_removed"] == 2
    assert r["corpus"] == 57 and r["group_n"] == 10


def test_marker_only_in_the_batch_is_a_selection_artifact():
    corpus = _corpus()
    corpus.append(_rec(99, "violation first", "CORRECTED"))
    r = rmf.floor(corpus, "violation", batch_ids=[corpus[-1]["id"]])
    assert r["verdict"] == "SELECTION-ARTIFACT" and r["group_n"] == 0
    assert "exceedance" not in r


def test_marker_on_every_record_is_insufficient_data():
    r = rmf.floor(_corpus(), r"\d")
    assert r["verdict"] == "INSUFFICIENT-DATA"


def test_unscored_outcomes_are_left_out():
    corpus = _corpus() + [_rec(70, "retry x", "EXPIRED"), _rec(71, "retry y", None)]
    r = rmf.floor(corpus, "retry", permutations=50)
    assert r["not_scored"] == 2 and r["corpus"] == 60 and r["group_n"] == 12


def test_controls_and_size_matched_word():
    r = rmf.floor(_corpus(), "retry", permutations=50)
    c = r["controls"]
    assert set(c) == {"id_without_date", "id_date_only"}
    # 'alpha' appears in 12 titles, the marker's own size; 'retry' itself is excluded.
    assert r["common_word"]["word"] == "alpha" and r["common_word"]["n"] == 12
    assert r["common_word"]["delta_pp"] == round(100 * (8 / 12 - 10 / 48), 2)


def test_position_field_is_allowed_and_used():
    corpus = _corpus()
    for x in corpus[:12]:
        x["position"], x["title"] = "retry holds", "plain %s" % x["id"]
    r = rmf.floor(corpus, "retry", fields=("position",), permutations=50)
    assert r["group_n"] == 12


def test_narrative_fields_are_refused(capsys):
    rc = rmf.main(["--regex", "x", "--fields", "title,resolution_note"], run=_runner(_corpus()))
    out = capsys.readouterr().out
    assert rc == 2 and "guard-4758" in out and "resolution_note" in out


def test_resolved_and_archived_dedupe_first_copy_wins(capsys):
    live = _corpus()
    stale = [dict(live[0], outcome="CONFIRMED")] + [_rec(80, "retry z", "CORRECTED")]
    rc = rmf.main(["--regex", "retry", "--json", "--permutations", "50"], run=_runner(live, stale))
    r = json.loads(capsys.readouterr().out)
    assert rc == 0 and r["records_read"] == 61 and r["group_n"] == 13
    assert r["group_rate"] == round(100 * 11 / 13, 2)


def test_unreadable_store_exits_2(capsys):
    rc = rmf.main(["--regex", "retry"], run=_runner(_corpus(), fail="archived"))
    assert rc == 2 and "unreadable" in capsys.readouterr().out


def test_text_output_names_floor_and_controls(capsys):
    rc = rmf.main(["--regex", "retry", "--permutations", "50"], run=_runner(_corpus()))
    out = capsys.readouterr().out
    assert rc == 0 and "exceedance" in out and "id[11:]" in out and "'alpha'" in out


def test_skill_step3_calls_the_script():
    text = SKILL.read_text(encoding="utf-8")
    step3 = text[text.index("## Step 3: Cross-Hypothesis Pattern Mining"):text.index("## Step 3.5")]
    assert "replay-marker-floor.sh" in step3
    assert "Build the floor yourself" not in step3
